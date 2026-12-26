import { useState } from "react";
import type { Passage } from "../api/types";
import { plainText, sectionTitle } from "../lib/format";
import { Icon } from "./Icon";

/** A retrieved knowledge-base passage. Collapsed shows header + snippet; expanded shows full content. */
export function PassageCard({ passage, defaultOpen = false, highlight = false }:
  { passage: Passage; defaultOpen?: boolean; highlight?: boolean }) {
  const text = plainText(passage.content);
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className={`passage${highlight ? " passage--cited" : ""}`}>
      <button type="button" className="passage__head" aria-expanded={open} title={passage.citation_id} onClick={() => setOpen((o) => !o)}>
        <span className={`corpus corpus--${passage.corpus}`}>{passage.corpus}</span>
        <span className="passage__path">{sectionTitle(passage)}</span>
        <Icon name="chevron" size={14} className={`chev${open ? " chev--open" : ""}`} />
      </button>
      {open ? (
        <div className="passage__content">{text}</div>
      ) : (
        <div className="passage__snippet small muted">{text.slice(0, 160)}{text.length > 160 ? "…" : ""}</div>
      )}
    </div>
  );
}
