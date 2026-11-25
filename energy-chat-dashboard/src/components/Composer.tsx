import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import ChatInput from "./ChatInput";
import { studyLog } from "../study";

/* The prompt box every tab shares (Chat, Web, Image, Code), built from the
   Chat one: attached files as chips, 📎 Attach, paste or drop files onto it,
   a progress line while a prompt runs, and the tab's own toggles. */

type Props = {
    onSend: (text: string) => void;
    /* While a prompt runs */
    disabled?: boolean;
    placeholder?: string;
    /* Progress shown above the box while a prompt runs */
    statusText?: string | null;
    files: File[];
    onFilesChange: (files: File[]) => void;
    /* File types the tab takes, as for <input accept>; "" takes any */
    accept: string;
    /* false: one file, which replaces the last (the Image tab's picture) */
    multiple?: boolean;
    /* Documents the server already holds for this tab */
    storedDocs?: string[];
    /* The tab's own toggles, e.g. Deep think */
    children?: ReactNode;
};

function accepts(file: File, accept: string): boolean {
    if (!accept.trim()) return true;
    const name = file.name.toLowerCase();
    return accept.split(",").map((a) => a.trim().toLowerCase()).some((a) =>
        a.endsWith("/*") ? file.type.startsWith(a.slice(0, -1)) : a.startsWith(".") ? name.endsWith(a) : file.type === a,
    );
}

export default function Composer({
    onSend, disabled = false, placeholder, statusText, files, onFilesChange,
    accept, multiple = true, storedDocs = [], children,
}: Props) {
    const inputRef = useRef<HTMLInputElement | null>(null);
    const [dragging, setDragging] = useState(false);

    // Thumbnails for attached pictures
    const previews = useMemo(
        () => files.map((f) => (f.type.startsWith("image/") ? URL.createObjectURL(f) : null)),
        [files],
    );
    useEffect(() => () => previews.forEach((u) => u && URL.revokeObjectURL(u)), [previews]);

    function add(incoming: File[], via: "button" | "paste" | "drop") {
        const ok = incoming.filter((f) => accepts(f, accept));
        studyLog("attach", {
            via,
            files: incoming.map((f) => ({ name: f.name, size: f.size, type: f.type, accepted: ok.includes(f) })),
        });
        if (!ok.length) return;
        if (!multiple) {
            onFilesChange([ok.at(-1)!]);
            return;
        }
        // A file with the same name replaces the earlier one
        const names = new Set(ok.map((f) => f.name));
        onFilesChange([...files.filter((f) => !names.has(f.name)), ...ok]);
    }

    return (
        <div className="chat-input-container">
            <div
                className={`chat-input-card ${dragging ? "dragging" : ""}`}
                onPaste={(e) => {
                    const pasted = Array.from(e.clipboardData.files);
                    if (pasted.length) {
                        e.preventDefault();
                        add(pasted, "paste");
                    }
                }}
                onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
                onDragLeave={() => setDragging(false)}
                onDrop={(e) => {
                    e.preventDefault();
                    setDragging(false);
                    add(Array.from(e.dataTransfer.files), "drop");
                }}
            >
                {disabled && statusText && <div className="composer-status">{statusText}</div>}

                {files.length > 0 && (
                    <div className="composer-files">
                        {files.map((f, i) => (
                            <span key={f.name} className="composer-file" title={f.name}>
                                {previews.at(i)
                                    ? <img src={previews.at(i)!} alt="" className="composer-thumb" />
                                    : <span className="composer-file-icon">📄</span>}
                                <span className="composer-file-name">{f.name}</span>
                                <button
                                    type="button"
                                    className="composer-file-remove"
                                    onClick={() => {
                                        studyLog("remove_attachment", { name: f.name });
                                        onFilesChange(files.filter((x) => x !== f));
                                    }}
                                    aria-label={`Remove ${f.name}`}
                                    disabled={disabled}
                                >
                                    ✕
                                </button>
                            </span>
                        ))}
                    </div>
                )}

                <input
                    ref={inputRef}
                    type="file"
                    multiple={multiple}
                    accept={accept}
                    onChange={(e) => {
                        add(Array.from(e.target.files ?? []), "button");
                        e.target.value = "";
                    }}
                    style={{ display: "none" }}
                />

                <ChatInput onSend={onSend} disabled={disabled} placeholder={placeholder} />

                <div className="chat-input-controls">
                    {children}
                    <button
                        type="button"
                        className="input-pill"
                        onClick={() => inputRef.current?.click()}
                        title="Attach files, or paste or drop them here"
                        disabled={disabled}
                    >
                        <span className="input-pill-icon">📎</span>
                        Attach
                    </button>
                    {storedDocs.length > 0 && (
                        <span className="composer-stored" title={storedDocs.join(", ")}>
                            📄 {storedDocs.length} stored doc{storedDocs.length > 1 ? "s" : ""}
                        </span>
                    )}
                </div>
            </div>
        </div>
    );
}
