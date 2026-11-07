import { useEffect, useRef, useState } from "react";
import ChatHistory from "./ChatHistory";
import Composer from "./Composer";
import { ApiError, streamImageAnalysis, type ImageTurn, type InferenceMetrics } from "../api";

type Msg = { role: "user" | "bot"; text: string; metrics?: InferenceMetrics; files?: string[] };

/* What the model has been asked and has answered about the attached picture,
   so follow-up questions have context; prompt tokens let the GPT-4o estimate
   count only what's new. A different picture starts over. */
type Conversation = { turns: ImageTurn[]; promptTokens: number };

const GREETING: Msg = {
  role: "bot",
  text: "Attach a picture (📎, or paste or drop it here), then ask about it. It stays attached, so you can ask follow-up questions.",
};

const EMPTY: Conversation = { turns: [], promptTokens: 0 };

function load<T>(key: string, fallback: T): T {
  try {
    const saved = localStorage.getItem(key);
    return saved ? (JSON.parse(saved) as T) : fallback;
  } catch {
    return fallback;
  }
}

function save(key: string, value: unknown) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* quota exceeded */ }
}

// A File can't go in localStorage, but a data URL can, so the picture
// survives a tab switch (the pane unmounts like every other tab)
function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

async function dataUrlToFile(dataUrl: string, filename: string): Promise<File> {
  const blob = await (await fetch(dataUrl)).blob();
  return new File([blob], filename, { type: blob.type });
}

export default function ImageAnalysisPane({ model }: { model?: string }) {
  const [messages, setMessages] = useState<Msg[]>(() => load("ai4all.image.messages", [GREETING]));
  const [files, setFiles] = useState<File[]>([]);
  const conversation = useRef<Conversation>(load("ai4all.image.conversation", EMPTY));
  const [isStreaming, setIsStreaming] = useState(false);
  // e.g. "Waiting in line — 1 ahead of you", shown until the first words arrive
  const [statusText, setStatusText] = useState<string | null>(null);

  useEffect(() => save("ai4all.image.messages", messages), [messages]);

  // Bring back the attached picture after a tab switch
  useEffect(() => {
    let dataUrl: string | null = null;
    try { dataUrl = localStorage.getItem("ai4all.image.dataUrl"); } catch { /* ignore */ }
    if (!dataUrl) return;
    const name = (() => { try { return localStorage.getItem("ai4all.image.name") || "image"; } catch { return "image"; } })();
    dataUrlToFile(dataUrl, name).then((f) => setFiles([f])).catch(() => {});
  }, []);

  function handleFilesChange(next: File[]) {
    const picture = next.at(0);
    if (picture !== files.at(0)) {
      conversation.current = EMPTY;
      save("ai4all.image.conversation", EMPTY);
    }
    setFiles(next);
    // A large photo's data URL can exceed the localStorage quota: it then
    // just won't survive a tab switch
    try {
      if (!picture) {
        localStorage.removeItem("ai4all.image.dataUrl");
        localStorage.removeItem("ai4all.image.name");
        return;
      }
    } catch { return; }
    readFileAsDataUrl(picture)
      .then((dataUrl) => {
        try {
          localStorage.setItem("ai4all.image.dataUrl", dataUrl);
          localStorage.setItem("ai4all.image.name", picture.name);
        } catch { /* quota exceeded */ }
      })
      .catch(() => {});
  }

  async function handleSend(text: string) {
    const prompt = text.trim();
    if (!prompt || !model || isStreaming) return;
    const picture = files.at(0);
    setMessages((m) => [...m, { role: "user", text: prompt, files: picture ? [picture.name] : undefined }]);
    if (!picture) {
      setMessages((m) => [...m, { role: "bot", text: "Attach a picture first: 📎 Attach, or paste or drop it here." }]);
      return;
    }

    setIsStreaming(true);
    let acc = "";
    try {
      await streamImageAnalysis(
        {
          prompt,
          model,
          image: picture,
          history: conversation.current.turns,
          prevPromptTokens: conversation.current.promptTokens,
        },
        (delta) => {
          acc += delta;
          setStatusText(null);
          // A user message was just appended, so any bot tail is this turn's
          setMessages((m) => {
            const base = m.at(-1)?.role === "bot" ? m.slice(0, -1) : m;
            return [...base, { role: "bot", text: acc }];
          });
        },
        setStatusText,
        (metrics, promptTokens) => {
          if (!acc) return;
          setMessages((m) => {
            const last = m.at(-1);
            return last?.role === "bot" ? [...m.slice(0, -1), { ...last, metrics }] : m;
          });
          conversation.current = {
            turns: [...conversation.current.turns, { role: "user", content: prompt }, { role: "assistant", content: acc }],
            promptTokens,
          };
          save("ai4all.image.conversation", conversation.current);
        },
      );
    } catch (err) {
      console.error(err);
      setMessages((m) => [...m, {
        role: "bot",
        text: err instanceof ApiError ? err.message : "Sorry, something went wrong while analyzing the image.",
      }]);
    } finally {
      setIsStreaming(false);
      setStatusText(null);
    }
  }

  return (
    <div style={{ display: "grid", gridTemplateRows: "auto 1fr auto", gap: 12, height: "100%", minHeight: 0 }}>
      <div className="panel">
        <div className="panel-body">
          <div style={{ fontWeight: 500 }}>Image analysis</div>
          <div style={{ fontSize: 12, opacity: 0.8 }}>Model: {model || "loading default model…"}</div>
        </div>
      </div>

      <ChatHistory messages={messages} isStreaming={isStreaming} />

      <Composer
        onSend={handleSend}
        disabled={isStreaming}
        placeholder="Ask about the picture…"
        statusText={statusText}
        files={files}
        onFilesChange={handleFilesChange}
        accept="image/*"
        multiple={false}
      />
    </div>
  );
}
