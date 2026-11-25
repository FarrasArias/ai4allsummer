import { useEffect, useState, useRef } from "react";
import ChatHistory, { type Msg } from "./ChatHistory";
import Composer from "./Composer";
import EmptyState from "./EmptyState";
import { ApiError, streamChat, streamAgentChat, withAgentFiles, getRagDocuments, type AgentEvent, type Source } from "../api";
import { thumbnailsFor } from "../thumbs";
import { studyLog } from "../study";

type Props = {
    model?: string;
    onUserPrompt?: (m: { ts: number; text: string; words: number; chars: number }) => void;
    onHistoryChange?: (history: Msg[]) => void;
    onModelChange?: (model: string) => void;
    onFileCountChange?: (count: number) => void;
    /* Agent mode runs shell commands on the host Mac: only offered there */
    allowAgent?: boolean;
};

type ThinkingMode = "fast" | "deep";

const ACCEPT = ".pdf,.txt,.md,.docx,.csv,.png,.jpg,.jpeg,.webp,.gif,.bmp";

export default function ChatPane({
    model,
    onUserPrompt,
    onHistoryChange,
    onModelChange,
    onFileCountChange,
    allowAgent = false,
}: Props) {
    const [messages, setMessages] = useState<Msg[]>(() => {
        try {
            const saved = localStorage.getItem("ai4all.chat.messages");
            if (saved) {
                const parsed = JSON.parse(saved) as Msg[];
                if (Array.isArray(parsed) && parsed.length > 0) return parsed;
            }
        } catch { /* ignore */ }
        return [{ role: "bot", text: "Hi! Ask me anything." }];
    });

    const [files, setFiles] = useState<File[]>([]);
    const [thinkingMode, setThinkingMode] = useState<ThinkingMode>("fast");
    const [agentMode, setAgentMode] = useState(false);
    // Answer from the stored documents only (or say it isn't in them)
    const [docsOnly, setDocsOnly] = useState<boolean>(() => {
        try { return localStorage.getItem("ai4all.chat.docsOnly") === "1"; } catch { return false; }
    });
    useEffect(() => {
        try { localStorage.setItem("ai4all.chat.docsOnly", docsOnly ? "1" : "0"); } catch { /* ignore */ }
    }, [docsOnly]);
    const [isStreaming, setIsStreaming] = useState(false);
    const [statusText, setStatusText] = useState<string | null>(null);
    const [serverDocs, setServerDocs] = useState<string[]>([]);
    const agentAbortRef = useRef<(() => void) | null>(null);
    const [waitingForFirstDelta, setWaitingForFirstDelta] = useState(false);

    // Deep think is the same model with its thinking turned on
    const activeModel = model;

    // Keep App in sync
    useEffect(() => { onHistoryChange?.(messages); }, [messages, onHistoryChange]);

    // Report file count changes
    useEffect(() => { onFileCountChange?.(files.length); }, [files.length, onFileCountChange]);

    // Auto-persist chat
    useEffect(() => {
        try { localStorage.setItem("ai4all.chat.messages", JSON.stringify(messages)); }
        catch { /* quota exceeded */ }
    }, [messages]);

    // Refresh server docs
    function refreshServerDocs(model?: string) {
        if (!model) return;
        getRagDocuments("chat", model).then(setServerDocs).catch(() => {});
    }
    useEffect(() => { refreshServerDocs(activeModel); }, [activeModel]);

    async function handleSend(text: string) {
        const trimmed = text.trim();
        if (!trimmed) return;

        if (!activeModel) {
            setMessages((m) => [...m, {
                role: "bot",
                text: "The model isn't available yet. Try again in a moment.",
            }]);
            return;
        }

        if (onUserPrompt) {
            const words = trimmed.split(/\s+/).length;
            onUserPrompt({ ts: Date.now(), text, words, chars: text.length });
        }

        // Attachments go with this message: documents are then kept on the
        // server (stored docs), pictures are seen with this question
        const sending = files;
        setFiles([]);
        setIsStreaming(true);
        setWaitingForFirstDelta(true);

        onModelChange?.(activeModel);
        const images = sending.length ? await thumbnailsFor(sending) : [];
        setMessages((m) => [...m, {
            role: "user",
            text,
            files: sending.length ? sending.map((f) => f.name) : undefined,
            images: images.length ? images : undefined,
        }]);

        if (agentMode) {
            let acc = "";
            let prompt = text;
            try {
                prompt = await withAgentFiles(text, sending);
            } catch (err) {
                setMessages((m) => [...m, { role: "bot", text: err instanceof ApiError ? err.message : "Couldn't save the attached files." }]);
                setIsStreaming(false); setWaitingForFirstDelta(false);
                return;
            }
            const abort = streamAgentChat(
                { prompt, model: activeModel },
                (event: AgentEvent) => {
                    if (event.type === "status") {
                        setStatusText(event.text);
                        return;
                    }
                    if (event.type === "thinking") {
                        setWaitingForFirstDelta(false);
                        setStatusText("Agent is working…");
                        return;
                    }
                    if (event.type === "assistant") {
                        setWaitingForFirstDelta(false);
                        setStatusText(null);
                        acc += event.content;
                    } else if (event.type === "tool_start") {
                        setWaitingForFirstDelta(false);
                        setStatusText(`Running ${event.tool}…`);
                        const argsPreview = Object.entries(event.args || {})
                            .map(([k, v]) => `${k}: ${String(v).slice(0, 80)}`)
                            .join(", ");
                        acc += `\n\n> **Tool:** \`${event.tool}\` ${argsPreview ? `— ${argsPreview}` : ""}\n`;
                    } else if (event.type === "tool_result") {
                        const status = event.ok ? "OK" : "FAILED";
                        const preview = (event.content || "").slice(0, 200);
                        acc += `> Result (${status}): ${preview}${event.content?.length > 200 ? "…" : ""}\n\n`;
                    } else if (event.type === "error") {
                        acc += `\n\n**Error:** ${event.error}\n`;
                    }
                    setMessages((m) => {
                        const withoutBotTail = m[m.length - 1]?.role === "bot" ? m.slice(0, -1) : m;
                        return [...withoutBotTail, { role: "bot", text: acc }];
                    });
                },
                () => { setIsStreaming(false); setWaitingForFirstDelta(false); setStatusText(null); },
                (err) => {
                    console.error(err);
                    setMessages((m) => [...m, { role: "bot", text: "Agent error: " + err }]);
                    setIsStreaming(false); setWaitingForFirstDelta(false); setStatusText(null);
                },
            );
            agentAbortRef.current = abort;
        } else {
            let acc = "";
            let sources: Source[] | undefined;
            let firstDeltaReceived = false;
            const showAnswer = () => setMessages((m) => {
                const withoutBotTail = m[m.length - 1]?.role === "bot" ? m.slice(0, -1) : m;
                return [...withoutBotTail, { role: "bot", text: acc, sources }];
            });
            try {
                const metrics = await streamChat(
                    {
                        prompt: text, model: activeModel, files: sending, thinkingMode,
                        docMode: docsOnly ? "only" : "general",
                    },
                    (delta: string) => {
                        if (!firstDeltaReceived) {
                            firstDeltaReceived = true;
                            setWaitingForFirstDelta(false);
                            setStatusText(null);
                        }
                        acc += delta;
                        showAnswer();
                    },
                    undefined,
                    (status: string) => setStatusText(status),
                    (replaced: string) => {
                        acc = replaced;
                        showAnswer();
                    },
                    (found: Source[]) => { sources = found; },
                );
                if (metrics) {
                    setMessages((m) => {
                        const lastIdx = m.length - 1;
                        if (lastIdx >= 0 && m[lastIdx].role === "bot") {
                            const updated = [...m];
                            updated[lastIdx] = { ...updated[lastIdx], metrics };
                            return updated;
                        }
                        return m;
                    });
                }
            } catch (err) {
                console.error(err);
                setMessages((m) => [...m, {
                    role: "bot",
                    text: err instanceof ApiError
                        ? err.message
                        : "Sorry, something went wrong while generating a response.",
                }]);
            } finally {
                setIsStreaming(false);
                setWaitingForFirstDelta(false);
                setStatusText(null);
                refreshServerDocs(activeModel);
            }
        }
    }

    // Only show "Hi! Ask me anything." as empty
    const hasConversation = messages.length > 1 || (messages.length === 1 && messages[0].role === "user");

    return (
        <>
            {/* Chat history or empty state */}
            {hasConversation ? (
                <ChatHistory
                    messages={messages}
                    mode={agentMode ? "agent" : "chat"}
                    isStreaming={isStreaming}
                    thinkingMode={thinkingMode}
                    isWaitingForModel={waitingForFirstDelta}
                    waitingLabel={statusText}
                />
            ) : (
                <EmptyState tab="chat" />
            )}

            <Composer
                onSend={handleSend}
                disabled={isStreaming}
                statusText={statusText}
                files={files}
                onFilesChange={setFiles}
                accept={ACCEPT}
                storedDocs={agentMode ? [] : serverDocs}
            >
                <button
                    className={`input-pill ${thinkingMode === "deep" ? "active" : ""}`}
                    onClick={() => {
                        const next = thinkingMode === "deep" ? "fast" : "deep";
                        setThinkingMode(next);
                        studyLog("deep_think", { on: next === "deep", mode: "chat" });
                    }}
                    title={thinkingMode === "deep" ? "Switch to fast thinking" : "Switch to deep thinking"}
                >
                    <span className="input-pill-icon">🧠</span>
                    Deep think
                </button>

                {!agentMode && (serverDocs.length > 0 || files.some((f) => !f.type.startsWith("image/"))) && (
                    <button
                        className={`input-pill ${docsOnly ? "active" : ""}`}
                        onClick={() => {
                            setDocsOnly(!docsOnly);
                            studyLog("docs_only", { on: !docsOnly });
                        }}
                        title={docsOnly
                            ? "Answering from your documents only. Click to also use general knowledge."
                            : "Answer from your documents only: if they don't say, it tells you instead of guessing"}
                    >
                        <span className="input-pill-icon">📄</span>
                        Docs only
                    </button>
                )}

                {allowAgent && (
                    <button
                        className={`input-pill ${agentMode ? "active" : ""}`}
                        onClick={() => {
                            setAgentMode(!agentMode);
                            studyLog("agent_mode", { on: !agentMode });
                        }}
                        title={agentMode ? "Disable agent mode" : "Enable agent mode (tools)"}
                    >
                        <span className="input-pill-icon">🤖</span>
                        Agent
                    </button>
                )}
            </Composer>
        </>
    );
}
