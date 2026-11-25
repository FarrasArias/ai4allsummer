# chat_core.py

import json
import logging
from pathlib import Path

from utilities.main_model import KEEP_ALIVE, MAIN_MODEL
from typing import List, Dict, Optional

import ollama

from utilities.rag_store import RagStore, public_sources, with_excerpts
from utilities.doc_loaders import document_title, extract_document, segments_to_text
from utilities import doc_figures
from utilities.cloud_estimate import new_tokens
from utilities.think_filter import ThinkLeakFilter

# Times one answer may look at document pages (doc_figures.look_at_pages)
MAX_LOOKS = 2

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)



class OllamaChat:
    """
    Shared chat engine with:
      - Conversation memory
      - Document window (PDF/DOCX/TXT/CSV)
      - Approximate context tracking
    Designed to be reusable by both a CLI and a FastAPI server.
    """
    def __init__(self, model: str = MAIN_MODEL, max_context_tokens: int = 120_000,
                 rag_dir: Path = Path("rag_cache")):
        self.model = model
        self.max_context_tokens = max_context_tokens

        # Full conversation history: list of {"role": ..., "content": ...}
        # (user messages may also carry an "images" list of base64 strings)
        self.conversation_history: List[Dict[str, object]] = []

        # Concatenated text of all loaded documents (fallback when RAG is unavailable)
        self.document_context: str = ""

        # RAG store: uploaded documents are chunked + embedded here, and only
        # the chunks relevant to each question are injected into the prompt.
        # Persisted under rag_dir (the user's rag_cache/) so uploads survive
        # backend restarts.
        safe_model = "".join(c if c.isalnum() or c in "._-" else "_" for c in model)
        self.rag = RagStore(persist_dir=Path(rag_dir) / f"chat_{safe_model}")

        # Names of loaded files (restored from a persisted store for dedup)
        self.loaded_files: List[str] = list(self.rag.document_names())

        # Token counts from the most recent streaming response
        self._last_eval_count: int = 0
        self._last_prompt_eval_count: int = 0
        self._last_user_prompt_tokens: int = 0
        # Tokens the last answer processed over all its model calls: new
        # input and output (for the cloud comparison, utilities/cloud_estimate.py)
        self.answer_tokens: Dict[str, int] = {"input": 0, "output": 0}

        # Verify model is present locally (will raise if missing)
        try:
            ollama.show(self.model)
            logger.info(f"✓ Model {self.model} is ready")
        except Exception as e:
            logger.error(
                f"Model {self.model} not found. "
                f"Pull it with: ollama pull {self.model}"
            )
            raise

    # ----------------------
    # Context / token helpers
    # ----------------------
    def _estimate_tokens(self, text: str) -> int:
        """
        Rough token estimation: ≈ 1 token per 4 characters (English-ish).
        """
        return len(text) // 4

    def _check_context_size(self) -> Dict[str, float]:
        """
        Compute current document + conversation token usage.
        """
        doc_tokens = self._estimate_tokens(self.document_context)
        # Estimate from message text only — base64 image payloads would
        # massively inflate a character-based token estimate
        conv_text = " ".join(
            str(m.get("content", "") or "") for m in self.conversation_history
        )
        conv_tokens = self._estimate_tokens(conv_text)
        total_tokens = doc_tokens + conv_tokens

        return {
            "document_tokens": doc_tokens,
            "conversation_tokens": conv_tokens,
            "total_tokens": total_tokens,
            "remaining_tokens": self.max_context_tokens - total_tokens,
            "utilization_pct": (total_tokens / self.max_context_tokens) * 100
            if self.max_context_tokens > 0 else 0.0,
        }

    # -------------
    # Load documents (text extraction lives in utilities/doc_loaders.py,
    # shared with the web mode)
    # -------------
    def add_document(self, file_path: str, figures: Optional[doc_figures.Figures] = None) -> Dict[str, object]:
        """
        Add a document file into the running context.

        - Supports PDF, DOCX/DOC, TXT, CSV.
        - figures: descriptions of its pictures, from doc_figures.describe().
        - Appends text into self.document_context with a clear header.
        - Tracks approximate context usage and logs warnings if high.

        Returns summary metadata about the loaded file.
        """
        path = Path(file_path)

        if not path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        # The frontend re-sends loaded files with every prompt — skip
        # re-indexing a document we already have
        if path.name in self.loaded_files:
            return {"filename": path.name, "skipped": True}

        # Size in MB (for logging / UX)
        file_size_mb = path.stat().st_size / (1024 * 1024)
        if file_size_mb > 10:
            logger.warning(
                f"Large file detected: {file_size_mb:.1f} MB – may take time to process."
            )

        try:
            # Extract text segments (per-page for PDFs, so excerpts can cite
            # pages), with the figures' descriptions
            segments = extract_document(str(path), figures)
            content = segments_to_text(segments)

            # Prefer RAG indexing: chunks are embedded now and only the
            # relevant ones are retrieved per question. If embeddings are
            # unavailable, fall back to stuffing the full text into context.
            rag_info = self.rag.add_document(path.name, segments, title=document_title(str(path)))
            if rag_info is None:
                banner = (
                    "\n\n"
                    + "=" * 60
                    + f"\n=== Document: {path.name} ===\n"
                    + "=" * 60
                    + "\n"
                )
                self.document_context += banner + content
            self.loaded_files.append(path.name)

            context_info = self._check_context_size()
            estimated_tokens = self._estimate_tokens(content)

            result = {
                "filename": path.name,
                "size_mb": file_size_mb,
                "chars": len(content),
                "estimated_tokens": estimated_tokens,
                "context_utilization": f"{context_info['utilization_pct']:.1f}%",
                "rag_chunks": rag_info.get("chunks") if rag_info else None,
            }

            logger.info(
                f"✓ Loaded {path.name} "
                f"({len(content)} chars, ~{estimated_tokens} tokens)"
            )

            if context_info["utilization_pct"] > 80:
                logger.warning(
                    f"⚠ Context usage high: {context_info['utilization_pct']:.1f}%"
                )

            return result

        except Exception as e:
            logger.error(f"Failed to load {file_path}: {e}")
            raise

    def reindex_document(self, file_path: str) -> Dict[str, object]:
        """Add a document, replacing any copy of it already in the index.

        add_document() skips a filename it is already holding, and the RAG
        store appends unconditionally — so a file whose contents grow over
        time (a conduct log) needs its previous chunks dropped first, or
        retrieval ends up serving several stale copies of it.
        """
        name = Path(file_path).name
        removed = self.rag.remove_document(name)

        if name in self.loaded_files:
            if not removed and not self.rag.is_available():
                # Without RAG, add_document() concatenated this file's text
                # into document_context, which can't be surgically undone.
                # Re-adding would duplicate it, so decline instead.
                logger.info("Skipping re-index of %s: no RAG, text is inlined", name)
                return {"filename": name, "skipped": True, "reason": "no_rag_fallback"}
            self.loaded_files.remove(name)

        return self.add_document(file_path)

    def remove_document(self, name: str) -> int:
        """Drop one document from the index by filename. Returns chunks removed.

        The inverse of add_document() for a single file, so a document can be
        un-indexed without clear_documents() taking everything else with it.
        """
        removed = self.rag.remove_document(name)
        if name in self.loaded_files:
            self.loaded_files.remove(name)
        return removed

    def clear_documents(self) -> None:
        """
        Clear all loaded documents from context.
        """
        self.document_context = ""
        self.loaded_files = []
        self.rag.clear()
        logger.info("✓ Cleared all documents")

    # -------------
    # Conversation
    # -------------
    def clear_history(self) -> None:
        """
        Clear conversation history but leave documents loaded.
        """
        self.conversation_history = []
        logger.info("✓ Cleared conversation history")

    def reset(self) -> None:
        """
        Clear both conversation history and documents.
        """
        self.conversation_history = []
        self.document_context = ""
        self.loaded_files = []
        self.rag.clear()
        logger.info("✓ Reset complete")

    def _build_messages(self, can_look: bool = False) -> List[Dict[str, object]]:
        """
        The messages for Ollama: one system message, then the conversation.

        The system message stays the same from one question to the next
        (only the whole-document fallback adds to it), so Ollama can reuse
        what it has already read of the conversation. Excerpts from the
        user's documents go with the current question instead (with_excerpts):
        in the system message they changed it every turn, and Ollama re-read
        the whole conversation for every question.
        """
        # Making charts is off for the study; describing the user's own
        # pictures and the figures in their documents is not. (The old
        # wording, "do NOT ... describe ... figures", had the model refuse
        # to talk about the figures it had just been shown.)
        system_content = (
            "You are a helpful assistant for a research study on how people use large "
            "language models.\n"
            "For now, do NOT create or suggest any charts, graphs, plots or other "
            "visualizations (as code, images or text art). If the user asks for one, "
            "respond with a written explanation instead. Describing and explaining "
            "pictures the user attaches, and figures in their documents, is fine."
        )
        if self.document_context:
            # Embeddings unavailable: the whole documents, as before
            system_content += (
                "\n\nYou have access to the following documents. Use them to answer "
                "questions when relevant. If the documents don't contain the answer, "
                "use your general knowledge to help the user.\n"
                "When citing information from documents, mention which document you "
                "are referencing.\n\n"
                f"{self.document_context}"
            )
        if can_look:
            system_content += "\n\n" + doc_figures.PAGE_TOOL_RULE

        messages: List[Dict[str, object]] = [{"role": "system", "content": system_content}]
        messages.extend(self.conversation_history)
        return messages

    def _previous_question(self) -> Optional[str]:
        """The user's last question before the current one, for follow-ups."""
        users = [m for m in self.conversation_history if m.get("role") == "user"]
        return str(users[-2]["content"]) if len(users) >= 2 else None

    def _search(self, question: str) -> List[dict]:
        if not self.rag.has_documents():
            return []
        return self.rag.search(question, previous=self._previous_question())

    def chat(
        self,
        user_message: str,
        temperature: float = 0.7,
        images: Optional[List[str]] = None,
    ) -> str:
        """
        Non-streaming chat convenience method.

        - Updates conversation history.
        - Returns the full assistant response as a string.
        """
        # Pre-check context utilization
        context_info = self._check_context_size()
        if context_info["utilization_pct"] > 90:
            logger.warning(
                "Context near limit – consider clearing history or documents."
            )

        # Append user message to history (images are base64 strings and
        # require a vision-capable model, e.g. qwen2.5vl)
        user_msg: Dict[str, object] = {"role": "user", "content": user_message}
        if images:
            user_msg["images"] = images
        self.conversation_history.append(user_msg)

        # Document excerpts relevant to this question go with it
        hits = self._search(user_message)
        messages = self._build_messages()
        if hits:
            messages[-1] = with_excerpts(user_msg, hits, "general")

        try:
            response = ollama.chat(
                model=self.model,
                keep_alive=KEEP_ALIVE,
                messages=messages,
                stream=False,
                options={"temperature": temperature, "num_predict": -1},
            )
            full_response = response["message"]["content"]

            # Save assistant turn
            self.conversation_history.append(
                {"role": "assistant", "content": full_response}
            )

            return full_response

        except Exception as e:
            logger.error(f"Error during chat: {e}")
            # Roll back the last user message on failure
            if self.conversation_history and self.conversation_history[-1]["role"] == "user":
                self.conversation_history.pop()
            raise

    def stream_chat(
        self,
        user_message: str,
        thinking_mode: str = "fast",
        images: Optional[List[str]] = None,
        doc_mode: str = "general",
    ):
        """
        Streaming chat generator for use by servers:

          for chunk in ollama_chat.stream_chat("hello", thinking_mode="fast"):
              ...

        - thinking_mode controls generation style (fast vs deep) for the SAME model.
        - images: optional base64-encoded images attached to this message
          (requires a vision-capable model, e.g. qwen2.5vl).
        - doc_mode: "general" answers from the user's documents and general
          knowledge; "only" from the documents alone, saying when they don't
          have the answer.
        Yields {"sources": [...]} once, before the answer, when excerpts from
        the user's documents go with the question: the answer cites them as
        [1], [2].
        """
        context_info = self._check_context_size()
        if context_info["utilization_pct"] > 90:
            logger.warning(
                "Context near limit – consider clearing history or documents."
            )

        # Qwen3 native thinking toggle:
        #   think=True  → model uses its internal chain-of-thought reasoning before answering.
        #                  Reasoning tokens go into message.thinking (not streamed to user).
        #   think=False → model answers directly without the reasoning pass.
        #
        # Temperatures follow Qwen3's official recommendations:
        #   deep  → 0.6  (slightly lower to keep reasoning coherent)
        #   fast  → 0.7  (standard)
        if thinking_mode == "deep":
            temperature = 0.6
            num_predict = -1   # let it think as long as needed
            think = True
        else:
            temperature = 0.6
            num_predict = -1
            think = False

        # Retrieve document excerpts relevant to this question (RAG).
        # This embeds the query on the GPU, so it happens inside the
        # energy-metered window in server.py.
        # NOTE: this generator yields str chunks (response text) and dict
        # events ({"status": ...} progress traces) — the server tells them apart.
        # Append user message, then build messages
        user_msg: Dict[str, object] = {"role": "user", "content": user_message}
        if images:
            user_msg["images"] = images
        self.conversation_history.append(user_msg)
        self._last_user_prompt_tokens = self._estimate_tokens(user_message)

        hits: List[dict] = []
        if self.rag.has_documents():
            yield {"status": "Searching your documents…"}
            hits = self._search(user_message)
            if hits:
                yield {"sources": public_sources(hits)}
        # Uploaded PDFs are kept, so the model may look at their pages when a
        # figure's stored description isn't enough
        can_look = bool(self.rag.kept_files())
        messages = self._build_messages(can_look)
        if hits:
            # The excerpts go with this question only; the history keeps the
            # question as it was asked
            messages[-1] = with_excerpts(user_msg, hits, doc_mode)

        full_response = ""
        self.answer_tokens = {"input": 0, "output": 0}
        total_output = 0

        try:
            looks = 0
            while True:
                stream = ollama.chat(
                    model=self.model,
                    keep_alive=KEEP_ALIVE,
                    messages=messages,
                    stream=True,
                    think=think,
                    tools=[doc_figures.PAGE_TOOL] if can_look and looks < MAX_LOOKS else None,
                    options={"temperature": temperature, "num_predict": num_predict},
                )
                reasoning_signaled = False
                step_text = ""
                tool_calls = []
                leak = ThinkLeakFilter()
                for chunk in stream:
                    msg = chunk.get("message", {}) or {}
                    raw = msg.get("content", "") or ""
                    tool_calls.extend(msg.get("tool_calls") or [])
                    # Deep-think models emit reasoning tokens before any visible
                    # text — surface that as a real progress trace once
                    if not step_text and not raw and not reasoning_signaled:
                        thinking_text = msg.get("thinking", "") or ""
                        if thinking_text:
                            reasoning_signaled = True
                            yield {"status": "Reasoning…"}
                    # Reasoning written into the answer by mistake is
                    # replaced by what follows it (utilities/think_filter.py)
                    pieces = leak.feed(raw)
                    if chunk.get("done"):
                        pieces += leak.flush()
                    for kind, text in pieces:
                        if kind == "reset":
                            full_response = full_response[: len(full_response) - len(step_text)]
                            step_text = ""
                            yield {"replace": full_response}
                            continue
                        if not step_text and full_response:
                            yield "\n\n"  # a new step after looking at pages
                            full_response += "\n\n"
                        step_text += text
                        full_response += text
                        yield text
                    # Capture token counts from the final chunk
                    if chunk.get("done"):
                        prompt_tokens = chunk.get("prompt_eval_count", 0) or 0
                        output_tokens = chunk.get("eval_count", 0) or 0
                        self.answer_tokens["input"] += new_tokens(prompt_tokens, self._last_prompt_eval_count)
                        self.answer_tokens["output"] += output_tokens
                        self._last_prompt_eval_count = prompt_tokens
                        total_output += output_tokens
                        self._last_eval_count = total_output

                if not tool_calls:
                    break
                # The model asked to see pages: render them and let it go on.
                # The images stay out of the saved history.
                looks += 1
                messages.append({"role": "assistant", "content": step_text, "tool_calls": tool_calls})
                for call in tool_calls:
                    content, images, status = doc_figures.look_at_pages(self.rag, call.function.arguments or {})
                    yield {"status": status}
                    tool_msg: Dict[str, object] = {"role": "tool", "tool_name": call.function.name, "content": content}
                    if images:
                        tool_msg["images"] = images
                    messages.append(tool_msg)

            # On success, record assistant response
            self.conversation_history.append(
                {"role": "assistant", "content": full_response}
            )

        except Exception as e:
            logger.error(f"Error during streaming chat: {e}")
            # On error, roll back last user message
            if self.conversation_history and self.conversation_history[-1]["role"] == "user":
                self.conversation_history.pop()
            raise

    # -------------
    # Introspection
    # -------------
    def get_status(self) -> Dict[str, object]:
        """
        Summarize current model, docs, turns, and context usage.
        """
        ctx = self._check_context_size()
        return {
            "model": self.model,
            "loaded_documents": self.loaded_files,
            "num_documents": len(self.loaded_files),
            "conversation_turns": len(self.conversation_history) // 2,
            "context_usage": ctx,
        }

    def export_conversation(self, filepath: str) -> None:
        """
        Export conversation + loaded files to JSON.
        """
        export_data = {
            "model": self.model,
            "loaded_files": self.loaded_files,
            "conversation": self.conversation_history,
        }
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(export_data, f, indent=2, ensure_ascii=False)
        logger.info(f"✓ Exported conversation to {filepath}")
