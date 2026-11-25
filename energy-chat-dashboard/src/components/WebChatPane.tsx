import { useEffect, useRef, useState } from "react";
import ChatHistory, { type Msg } from "./ChatHistory";
import Composer from "./Composer";
import { streamWebChat, resetWeb, getRagDocuments, type Source, type WebChatEvent } from "../api";
import { thumbnailsFor } from "../thumbs";
import { studyLog } from "../study";

// Documents are indexed (their pictures read); images go with the question
const ACCEPT = ".pdf,.txt,.md,.docx,.csv,.png,.jpg,.jpeg,.webp,.gif,.bmp";

type Props = {
  model?: string;
};

const GREETING_START = "Ask a question and I'll search the web when it helps answer accurately.";

// How Web search works: backend/utilities/web_tools.py
const WEB_GREETING: Msg = {
  role: "bot",
  text:
    GREETING_START + "\n\n" +
    "**Note:** Everything else in Uness stays on the computer running it. Web is the " +
    "exception: searches go to DuckDuckGo and other search engines, and pages are read from " +
    "their websites. They see that computer's address, never who asked. Before a search is " +
    "sent, emails, phone numbers and long ID or card numbers are removed, and the status line " +
    "shows exactly what was searched. The thinking and writing still happen on that computer.",
};

export default function WebChatPane({ model }: Props) {
  const [messages, setMessages] = useState<Msg[]>(() => {
    try {
      const saved = localStorage.getItem("ai4all.web.messages");
      if (saved) {
        const parsed = JSON.parse(saved) as Msg[];
        if (Array.isArray(parsed) && parsed.length > 0) {
          // Saved conversations keep the greeting they started with; show the current one
          if (parsed[0].role === "bot" && parsed[0].text.startsWith(GREETING_START)) parsed[0] = WEB_GREETING;
          return parsed;
        }
      }
    } catch { /* ignore */ }
    return [WEB_GREETING];
  });
  const [isLoading, setIsLoading] = useState(false);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  // Documents persisted server-side (RAG cache) — survives restarts
  const [serverDocs, setServerDocs] = useState<string[]>([]);
  const abortRef = useRef<(() => void) | null>(null);

  const activeModel = model;

  // Persist transcript so it survives tab switches and page refreshes
  useEffect(() => {
    try {
      localStorage.setItem("ai4all.web.messages", JSON.stringify(messages));
    } catch { /* ignore */ }
  }, [messages]);

  function refreshServerDocs(m?: string) {
    if (!m) return;
    getRagDocuments("web", m)
      .then(setServerDocs)
      .catch(() => { /* backend may be down — ignore */ });
  }
  useEffect(() => {
    refreshServerDocs(activeModel);
  }, [activeModel]); // eslint-disable-line react-hooks/exhaustive-deps

  async function handleSend(text: string) {
    const trimmed = text.trim();
    if (!trimmed || !activeModel || isLoading) return;

    const sending = files;
    setFiles([]);
    setIsLoading(true);
    setStatusText("Thinking…");
    const images = sending.length ? await thumbnailsFor(sending) : [];
    setMessages((prev) => [...prev, {
      role: "user",
      text: trimmed,
      files: sending.length ? sending.map((f) => f.name) : undefined,
      images: images.length ? images : undefined,
    }]);

    let acc = "";
    let sources: Source[] | undefined;
    const abort = streamWebChat(
      { prompt: trimmed, model: activeModel, files: sending },
      (event: WebChatEvent) => {
        if (event.type === "status") {
          setStatusText(event.text);
        } else if (event.type === "sources") {
          sources = event.sources;
        } else if (event.type === "assistant") {
          acc += (acc ? "\n\n" : "") + event.content;
          // A user message was just appended, so any bot tail is this turn's
          setMessages((prev) => {
            const next = [...prev];
            if (next[next.length - 1]?.role === "bot") next.pop();
            return [...next, { role: "bot", text: acc, sources }];
          });
        } else if (event.type === "error") {
          setMessages((prev) => [...prev, { role: "bot", text: `⚠️ ${event.error}` }]);
        } else if (event.type === "done" && event.inference_time_ms !== undefined) {
          // The answer's energy, and the GPT-4o estimate, under its text
          const metrics = {
            inference_time_ms: event.inference_time_ms,
            energy_wh: event.energy_wh ?? 0,
            cloud_wh: event.cloud_wh,
          };
          setMessages((prev) => {
            const last = prev[prev.length - 1];
            if (last?.role !== "bot" || !acc) return prev;
            return [...prev.slice(0, -1), { ...last, metrics }];
          });
        }
      },
      () => {
        setIsLoading(false);
        setStatusText(null);
        // Newly uploaded documents are indexed now — refresh the list
        refreshServerDocs(activeModel);
      },
      (err) => {
        console.error(err);
        setMessages((prev) => [
          ...prev,
          {
            role: "bot",
            text: "Sorry, something went wrong while calling the web-enabled model.",
          },
        ]);
        setIsLoading(false);
        setStatusText(null);
      },
    );
    abortRef.current = abort;
  }

  async function handleReset() {
    if (!activeModel) return;
    studyLog("reset", { mode: "web" });
    abortRef.current?.();
    try {
      await resetWeb(activeModel);
    } catch (err) {
      console.error("Failed to reset web session", err);
    }
    setIsLoading(false);
    setStatusText(null);
    setFiles([]);
    setServerDocs([]); // backend reset clears the RAG store too
    setMessages([
      {
        role: "bot",
        text: "Web chat context was reset. Ask a new question to start a fresh session.",
      },
    ]);
    try { localStorage.removeItem("ai4all.web.messages"); } catch { /* ignore */ }
  }

  return (
    <div
      style={{
        display: "grid",
        gridTemplateRows: "auto 1fr auto",
        gap: 12,
        height: "100%",
        minHeight: 0,
      }}
    >
      <div className="panel">
        <div
          className="panel-body"
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 8,
          }}
        >
          <div>
            <div style={{ fontWeight: 500 }}>Web</div>
            <div style={{ fontSize: 12, opacity: 0.8 }}>
              Searches the web when a question needs it
            </div>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <button
              type="button"
              onClick={handleReset}
              disabled={!activeModel}
              title="Start over: clears this conversation and the stored documents"
            >
              Reset web session
            </button>
          </div>
        </div>
      </div>

      <ChatHistory messages={messages} mode="web" isStreaming={isLoading} />

      <Composer
        onSend={handleSend}
        disabled={isLoading}
        placeholder="Ask anything; I'll search the web when it helps…"
        statusText={statusText}
        files={files}
        onFilesChange={setFiles}
        accept={ACCEPT}
        storedDocs={serverDocs}
      />
    </div>
  );
}
