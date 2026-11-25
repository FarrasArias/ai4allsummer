import { useEffect, useState } from "react";
import ChatHistory, { type Msg } from "./ChatHistory";
import Composer from "./Composer";
import { ApiError, getCodeFiles, resetVibe, streamCode, type ThinkingMode } from "../api";
import { studyLog } from "../study";

/* The Code tab for people online: a coding assistant that writes, explains
   and fixes code. Unlike the agent at the Mac (VibeCodingPane), it has no
   tools: it can't open files or run commands on the Mac. Attached code and
   text files are given to it to read (backend /api/vibe/chat). */

const STORAGE_KEY = "ai4all.code.messages";

const ACCEPT = [
    ".py", ".ipynb", ".r", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".hpp", ".cs", ".go",
    ".rs", ".php", ".rb", ".swift", ".kt", ".scala", ".m", ".html", ".css", ".scss", ".sql", ".sh", ".bash",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".json", ".xml", ".csv", ".md", ".txt",
].join(",");

const GREETING: Msg = {
    role: "bot",
    text: "Describe what you want to build or fix, or paste code. Attach code files for me to read.",
};

export default function CodeAssistantPane({ model }: { model?: string }) {
    const [messages, setMessages] = useState<Msg[]>(() => {
        try {
            const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
            if (Array.isArray(saved) && saved.length > 0) return saved;
        } catch { /* ignore */ }
        return [GREETING];
    });
    const [files, setFiles] = useState<File[]>([]);
    const [storedFiles, setStoredFiles] = useState<string[]>([]);
    const [thinkingMode, setThinkingMode] = useState<ThinkingMode>("fast");
    const [busy, setBusy] = useState(false);
    const [statusText, setStatusText] = useState<string | null>(null);
    const [waiting, setWaiting] = useState(false);

    useEffect(() => {
        try { localStorage.setItem(STORAGE_KEY, JSON.stringify(messages)); } catch { /* ignore */ }
    }, [messages]);

    function refreshFiles() {
        if (model) getCodeFiles(model).then(setStoredFiles).catch(() => {});
    }
    useEffect(refreshFiles, [model]);

    async function handleSend(text: string) {
        const trimmed = text.trim();
        if (!trimmed || !model || busy) return;
        const sending = files;
        setFiles([]);
        setBusy(true);
        setWaiting(true);
        setMessages((m) => [...m, { role: "user", text: trimmed, files: sending.length ? sending.map((f) => f.name) : undefined }]);

        let acc = "";
        const showAnswer = (extra: Partial<Msg> = {}) =>
            setMessages((m) => {
                const withoutTail = m[m.length - 1]?.role === "bot" ? m.slice(0, -1) : m;
                return [...withoutTail, { role: "bot", text: acc, ...extra }];
            });
        try {
            const metrics = await streamCode(
                { prompt: trimmed, model, files: sending, thinkingMode },
                (delta) => {
                    setWaiting(false);
                    setStatusText(null);
                    acc += delta;
                    showAnswer();
                },
                (status) => setStatusText(status),
                (replaced) => {
                    acc = replaced;
                    showAnswer();
                },
            );
            if (metrics && acc) showAnswer({ metrics });
        } catch (err) {
            setMessages((m) => [...m, {
                role: "bot",
                text: err instanceof ApiError ? err.message : "Sorry, something went wrong while writing the answer.",
            }]);
        } finally {
            setBusy(false);
            setWaiting(false);
            setStatusText(null);
            refreshFiles();
        }
    }

    async function handleReset() {
        if (!model) return;
        studyLog("reset", { mode: "code" });
        try { await resetVibe(model); } catch { /* ignore */ }
        setFiles([]);
        setStoredFiles([]);
        setMessages([GREETING]);
        try { localStorage.removeItem(STORAGE_KEY); } catch { /* ignore */ }
    }

    return (
        <div style={{ display: "grid", gridTemplateRows: "auto 1fr auto", gap: 12, height: "100%", minHeight: 0 }}>
            <div className="panel">
                <div className="panel-body" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                    <div>
                        <div style={{ fontWeight: 500 }}>Code</div>
                        <div style={{ fontSize: 12, opacity: 0.8 }}>
                            Writes, explains and fixes code. It reads the files you attach, and can't run anything.
                        </div>
                    </div>
                    <button type="button" onClick={handleReset} disabled={busy || !model}
                        title="Start over: clears this conversation and the attached files">
                        Reset
                    </button>
                </div>
            </div>

            <ChatHistory
                messages={messages}
                mode="code"
                isStreaming={busy}
                thinkingMode={thinkingMode}
                isWaitingForModel={waiting}
                waitingLabel={statusText}
            />

            <Composer
                onSend={handleSend}
                disabled={busy}
                placeholder="Describe a coding task, or paste code…"
                statusText={statusText}
                files={files}
                onFilesChange={setFiles}
                accept={ACCEPT}
                storedDocs={storedFiles}
            >
                <button
                    className={`input-pill ${thinkingMode === "deep" ? "active" : ""}`}
                    onClick={() => {
                        const next = thinkingMode === "deep" ? "fast" : "deep";
                        setThinkingMode(next);
                        studyLog("deep_think", { on: next === "deep", mode: "code" });
                    }}
                    title={thinkingMode === "deep" ? "Switch to fast thinking" : "Switch to deep thinking"}
                >
                    <span className="input-pill-icon">🧠</span>
                    Deep think
                </button>
            </Composer>
        </div>
    );
}
