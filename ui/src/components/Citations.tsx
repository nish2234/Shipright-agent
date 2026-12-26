import { useState } from "react";
import type { Passage } from "../api/types";
import { plainText, sectionTitle } from "../lib/format";
import { Icon } from "./Icon";

/** Citation ids on an action. When passages are available, each expands to the cited passage. */
export function Citations({ ids, passages }: { ids: string[]; passages?: Passage[] }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!ids.length) return null;
  const byId = new Map((passages ?? []).map((p) => [p.citation_id, p]));
  return (
    <div className="citations">
      <div className="label">Based on policy</div>
      <ul>
        {ids.map((id) => {
          const p = byId.get(id);
          const isOpen = open === id;
          return (
            <li key={id}>
              {p ? (
                <button type="button" className="citation citation--link" aria-expanded={isOpen} title={id}
                        onClick={() => setOpen(isOpen ? null : id)}>
                  <Icon name="chevron" size={14} className={`chev${isOpen ? " chev--open" : ""}`} />
                  <span>{sectionTitle(p)}</span>
                </button>
              ) : (
                <span className="citation mono" title={passages ? "Passage not stored on this case" : undefined}>{id}</span>
              )}
              {p && isOpen && (
                <blockquote className="citation__passage">
                  {plainText(p.content)}
                </blockquote>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
