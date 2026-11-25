import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { InferenceMetrics } from "../api";
import { formatEnergy } from "../format";
import CloudEstimate from "./CloudEstimate";
import CopyButton from "./CopyButton";

/* files: names of what was attached to a sent message; images: small
   copies of the pictures among them (thumbs.ts) */
export type Msg = { role: "user" | "bot"; text: string; metrics?: InferenceMetrics; files?: string[]; images?: string[] };
type Props = {
  messages: Msg[];
  /* Which tab this is, for the study record of copies */
  mode: string;
  isStreaming?: boolean;
  thinkingMode?: "fast" | "deep";
  isWaitingForModel?: boolean;
  // What's happening before the first words arrive, e.g. "Waiting in line —
  // 1 ahead of you"; without one, assume the model is loading
  waitingLabel?: string | null;
};

// Format milliseconds — always show ms for precise research data
function formatTime(ms: number): string {
  return `${ms}ms`;
}

// Format energy to human-readable string
// Rotating thinking messages for deep thinking mode
const THINKING_MESSAGES = [
  "Analyzing the question...",
  "Retrieving relevant knowledge...",
  "Evaluating possible approaches...",
  "Organizing the response...",
  "Composing final answer...",
];

export default function ChatHistory({ messages, mode, isStreaming = false, thinkingMode = "fast", isWaitingForModel = false, waitingLabel = null }: Props) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [thinkingMessageIndex, setThinkingMessageIndex] = useState(0);
  // A picture opened large
  const [zoomed, setZoomed] = useState<string | null>(null);

  useEffect(() => {
    if (!zoomed) return;
    const close = (e: KeyboardEvent) => { if (e.key === "Escape") setZoomed(null); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [zoomed]);

  useEffect(() => {
    ref.current?.scrollTo({
      top: ref.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages, isStreaming]);

  // Rotate thinking messages every 10 seconds during deep thinking
  useEffect(() => {
    if (!isStreaming || thinkingMode !== "deep") {
      setThinkingMessageIndex(0);
      return;
    }

    const interval = setInterval(() => {
      setThinkingMessageIndex((prev) => (prev + 1) % THINKING_MESSAGES.length);
    }, 10000); // 10 seconds

    return () => clearInterval(interval);
  }, [isStreaming, thinkingMode]);

  return (
    <div className="chat-history" ref={ref} aria-label="Chat history">
      {messages.map((m, i) => (
        <div key={i} className={`chat-bubble ${m.role}`}>
          {/* Avatar */}
          {m.role === "bot" && (
            <div className="chat-avatar bot-avatar" aria-hidden="true">U</div>
          )}
          <div className="bubble">
            {m.images && m.images.length > 0 && (
              <div className="bubble-images">
                {m.images.map((src, j) => (
                  <button key={j} type="button" className="bubble-image" onClick={() => setZoomed(src)} title="Show larger">
                    <img src={src} alt={`Attached picture ${j + 1}`} />
                  </button>
                ))}
              </div>
            )}
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                strong: ({ node, ...props }) => (
                  <strong className="markdown-bold" {...props} />
                ),
                em: ({ node, ...props }) => (
                  <em className="markdown-italic" {...props} />
                ),
                h1: ({ node, ...props }) => (
                  <h1 className="markdown-h1" {...props} />
                ),
                h2: ({ node, ...props }) => (
                  <h2 className="markdown-h2" {...props} />
                ),
                ul: ({ node, ...props }) => (
                  <ul className="markdown-ul" {...props} />
                ),
                ol: ({ node, ...props }) => (
                  <ol className="markdown-ol" {...props} />
                ),
                li: ({ node, ...props }) => (
                  <li className="markdown-li" {...props} />
                ),
                code: ({ node, ...props }) => (
                  <pre className="markdown-code-block">
                    <code {...props} />
                  </pre>
                ),
                table: ({ node, ...props }) => (
                  <div className="markdown-table-wrap">
                    <table className="markdown-table" {...props} />
                  </div>
                ),
                thead: ({ node, ...props }) => <thead {...props} />,
                tbody: ({ node, ...props }) => <tbody {...props} />,
                tr: ({ node, ...props }) => <tr {...props} />,
                th: ({ node, ...props }) => <th className="markdown-th" {...props} />,
                td: ({ node, ...props }) => <td className="markdown-td" {...props} />,
              }}
            >
              {m.text}
            </ReactMarkdown>
            {m.files && m.files.length > 0 && (
              <div className="bubble-files">📎 {m.files.join(", ")}</div>
            )}
            {/* Display inference metrics for bot messages */}
            {m.role === "bot" && m.metrics && (
              <div className="inference-metrics">
                <span title="Inference time">⏱ {formatTime(m.metrics.inference_time_ms)}</span>
                <span title="Energy consumption">⚡ {formatEnergy(m.metrics.energy_wh)}</span>
                <CloudEstimate wh={m.metrics.cloud_wh} />
                {(m.metrics.input_tokens != null || m.metrics.output_tokens != null) && (
                  <span title="Per-prompt: ~user message tokens → output tokens | Context: full prompt sent to model (grows with history)">
                    Tokens: ~{m.metrics.user_prompt_tokens ?? "?"} in → {m.metrics.output_tokens ?? "?"} out
                    <span style={{ opacity: 0.6, marginLeft: 6 }}>(ctx: {m.metrics.input_tokens ?? "?"})</span>
                  </span>
                )}
              </div>
            )}
            {/* Copy: every prompt, and every answer once it's written (not the greeting) */}
            {m.text && (m.role === "user" || (i > 0 && !(isStreaming && i === messages.length - 1))) && (
              <div className="bubble-actions">
                <CopyButton text={m.text} what={m.role === "user" ? "prompt" : "answer"} mode={mode} />
              </div>
            )}
          </div>
          {/* User avatar */}
          {m.role === "user" && (
            <div className="chat-avatar user-avatar" aria-hidden="true">👤</div>
          )}
        </div>
      ))}

      {isStreaming && (
        <div className="chat-bubble bot">
            <div className="chat-avatar bot-avatar" aria-hidden="true">U</div>
            <div
            className="bubble typing-indicator"
            aria-label="Assistant is responding"
            >
                {isWaitingForModel ? (
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span className="model-loading-spinner" style={{ fontSize: 16 }}>⟳</span>
                    <span style={{ fontSize: 13, fontStyle: "italic", opacity: 0.9 }}>
                      {waitingLabel ?? "Loading model into GPU…"}
                    </span>
                  </div>
                ) : thinkingMode === "deep" ? (
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span style={{ fontSize: 13, fontStyle: "italic", opacity: 0.9 }}>
                      {THINKING_MESSAGES[thinkingMessageIndex]}
                    </span>
                    <span className="thinking-dots">
                      <span></span>
                      <span></span>
                      <span></span>
                    </span>
                  </div>
                ) : (
                  <>
                    <span></span>
                    <span></span>
                    <span></span>
                  </>
                )}
            </div>
        </div>
        )}

      {zoomed && (
        <div className="image-zoom" role="dialog" aria-label="Attached picture" onClick={() => setZoomed(null)}>
          <img src={zoomed} alt="Attached picture, larger" />
        </div>
      )}
    </div>
  );
}
