import { API_BASE } from "./api";

/* How a study participant uses the app: tabs, buttons, copies, attachments,
   the model menu, the page being hidden or shown. Sent to the server in
   small batches and kept in their study record with their prompts and
   answers (backend/utilities/study_log.py).

   Off unless the signed-in person is a study participant: App turns it on
   from /api/me. For everyone else studyLog() does nothing. */

type StudyEvent = { t: number; action: string } & Record<string, unknown>;

let enabled = false;
let queue: StudyEvent[] = [];
let timer: ReturnType<typeof setTimeout> | undefined;

const FLUSH_MS = 3000;

export function setStudyRecording(on: boolean) {
    if (on === enabled) return;
    enabled = on;
    if (on) {
        document.addEventListener("visibilitychange", onVisibility);
        window.addEventListener("pagehide", onPageHide);
        studyLog("app_open", { width: window.innerWidth, height: window.innerHeight });
    } else {
        document.removeEventListener("visibilitychange", onVisibility);
        window.removeEventListener("pagehide", onPageHide);
        queue = [];
    }
}

export function isStudyRecording(): boolean {
    return enabled;
}

/* Record one thing the participant did, e.g. studyLog("tab", { to: "web" }) */
export function studyLog(action: string, data: Record<string, unknown> = {}) {
    if (!enabled) return;
    queue.push({ t: Date.now(), action, ...data });
    if (queue.length >= 50) flush();
    else if (!timer) timer = setTimeout(flush, FLUSH_MS);
}

function flush(keepalive = false) {
    clearTimeout(timer);
    timer = undefined;
    if (!queue.length) return;
    const events = queue;
    queue = [];
    // Plain fetch, not apiFetch: a 401 here shouldn't sign the person out
    // in the middle of what they're doing
    fetch(`${API_BASE}/api/study/events`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Uness-Client": "1" },
        body: JSON.stringify({ events }),
        keepalive,
    }).catch(() => { /* offline: these few events are lost */ });
}

function onVisibility() {
    studyLog(document.visibilityState === "hidden" ? "page_hidden" : "page_visible");
    if (document.visibilityState === "hidden") flush(true);
}

function onPageHide() {
    studyLog("page_closed");
    flush(true);
}
