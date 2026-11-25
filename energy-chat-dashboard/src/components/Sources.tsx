import type { Source } from "../api";
import { studyLog } from "../study";

/* Under an answer: the excerpts from the person's documents that went with
   the question, which the answer cites as [1], [2]. Each opens to show the
   passage itself, so the answer can be checked against it. */

type Props = {
    sources: Source[];
    open: number | null;
    onToggle: (n: number | null) => void;
    mode: string;
};

/* "paper.pdf · p. 4 · Methods": the file name, short enough that the page
   and section show; the full title is in the tooltip */
export function sourceLabel(s: Source): string {
    const parts = [s.source];
    if (s.page != null) parts.push(`p. ${s.page}`);
    if (s.section && s.section !== s.title) parts.push(s.section);
    return parts.join(" · ");
}

export default function Sources({ sources, open, onToggle, mode }: Props) {
    return (
        <div className="sources">
            <div className="sources-title">Sources from your documents</div>
            <ol className="sources-list">
                {sources.map((s) => (
                    <li key={s.n} id={`source-${s.n}`} className={open === s.n ? "is-open" : ""}>
                        <button
                            type="button"
                            className="source-head"
                            aria-expanded={open === s.n}
                            onClick={() => {
                                const next = open === s.n ? null : s.n;
                                onToggle(next);
                                if (next !== null) studyLog("open_source", { mode, n: s.n, source: s.source, page: s.page ?? null });
                            }}
                            title={s.title ? `${s.title} (${s.source})` : s.source}
                        >
                            <span className="source-n">{s.n}</span>
                            <span className="source-label">{sourceLabel(s)}</span>
                        </button>
                        {open === s.n && (
                            <div className="source-text">
                                {s.title && <div className="source-title">{s.title}</div>}
                                {s.text.replace(/^## /gm, "")}
                            </div>
                        )}
                    </li>
                ))}
            </ol>
        </div>
    );
}

/* Answer text with [1], [2][3] or [1, 3] turned into links to the sources
   (#cite-n), outside code. Numbers that aren't a source stay as they are. */
export function linkCitations(text: string, count: number): string {
    if (!count) return text;
    return text
        .split(/(```[\s\S]*?(?:```|$)|`[^`\n]*`)/)
        .map((part, i) =>
            i % 2 === 1
                ? part
                : part.replace(/\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\](?!\()/g, (whole, nums: string) => {
                      const ns = nums.split(",").map((x) => Number(x.trim()));
                      if (!ns.every((n) => n >= 1 && n <= count)) return whole;
                      return ns.map((n) => `[\\[${n}\\]](#cite-${n})`).join("");
                  }),
        )
        .join("");
}
