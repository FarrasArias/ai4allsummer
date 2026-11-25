import { useEffect, useRef, useState } from "react";
import { studyLog } from "../study";

/* Copy a prompt or an answer: under every message, in every tab */

type Props = {
    text: string;
    /* What's being copied, for the study record: "prompt" | "answer" */
    what: "prompt" | "answer";
    mode: string;
};

/* Where the clipboard API is refused (some browsers, embedded views, a page
   not served over https), copying a selected hidden text box still works */
function copyTheOldWay(text: string): boolean {
    const box = document.createElement("textarea");
    box.value = text;
    box.setAttribute("readonly", "");
    box.style.position = "fixed";
    box.style.opacity = "0";
    document.body.appendChild(box);
    box.select();
    let ok = false;
    try {
        ok = document.execCommand("copy");
    } catch {
        ok = false;
    }
    document.body.removeChild(box);
    return ok;
}

export default function CopyButton({ text, what, mode }: Props) {
    const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
    const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    useEffect(() => () => clearTimeout(timer.current), []);

    async function copy() {
        let ok = true;
        try {
            await navigator.clipboard.writeText(text);
        } catch {
            ok = copyTheOldWay(text);
        }
        setState(ok ? "copied" : "failed");
        clearTimeout(timer.current);
        timer.current = setTimeout(() => setState("idle"), 1500);
        studyLog("copy", { what, mode, chars: text.length, ok });
    }

    const label = state === "copied" ? "Copied" : state === "failed" ? "Couldn't copy" : "Copy";
    return (
        <button
            type="button"
            className={`copy-btn ${state !== "idle" ? "is-" + state : ""}`}
            onClick={copy}
            title={what === "prompt" ? "Copy this prompt" : "Copy this answer"}
            aria-label={what === "prompt" ? "Copy this prompt" : "Copy this answer"}
        >
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                {state === "copied"
                    ? <path d="M3 8.5l3.2 3.2L13 5" />
                    : <><rect x="5" y="5" width="9" height="9" rx="1.2" /><path d="M2.5 11V3.2a.7.7 0 01.7-.7H11" /></>}
            </svg>
            <span>{label}</span>
        </button>
    );
}
