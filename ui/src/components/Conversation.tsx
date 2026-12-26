import { useEffect, useRef } from "react";
import type { ChatResponse } from "../api/types";
import { PipelineProgress } from "./Composer";
import { DecisionCard } from "./DecisionCard";
import { Icon } from "./Icon";

export interface Turn {
  id: number;
  role: "customer" | "agent";
  content: string;
  photo?: boolean;
  parentCaseId?: string | null;
  response?: ChatResponse;
}

export function Conversation({ turns, sending, customerName }:
  { turns: Turn[]; sending: boolean; customerName?: string }) {
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!turns.length && !sending) return; // keep the scenario picker at its heading on first load
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns.length, sending]);

  return (
    <div className="messages" aria-live="polite" aria-label="Conversation">
      {turns.map((t) => (
        <div key={t.id} className={`bubble-row bubble-row--${t.role}`}>
          <div className="bubble-meta small muted">
            {t.role === "customer" ? customerName ?? "Customer" : "ShipRight agent"}
            {t.photo && <span className="chip chip--xs"><Icon name="camera" size={12} /> photo attached</span>}
            {t.parentCaseId && <span className="chip chip--xs">re: {t.parentCaseId}</span>}
          </div>
          <div className={`bubble bubble--${t.role}`}>{t.content}</div>
          {t.response && <DecisionCard response={t.response} />}
        </div>
      ))}
      {sending && <PipelineProgress />}
      <div ref={endRef} />
    </div>
  );
}
