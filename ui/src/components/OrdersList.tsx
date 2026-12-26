import type { OrderSummaryView } from "../api/types";
import { formatDate, formatMoney, humanize } from "../lib/format";
import { Badge, type Tone } from "./Badge";

const SHIP_TONES: Record<string, Tone> = {
  pending: "gray", label_created: "slate", in_transit: "blue", out_for_delivery: "blue",
  delivered: "green", exception: "amber", lost: "red",
};

interface Props {
  orders: OrderSummaryView[];
  onPick?: (order: OrderSummaryView) => void;
}

/** Customer's orders in the chat sidebar. Clicking one references it in the composer. */
export function OrdersList({ orders, onPick }: Props) {
  return (
    <ul className="orders" aria-label="Customer orders">
      {orders.map((o) => (
        <li key={o.id}>
          <button type="button" className="order" onClick={() => onPick?.(o)}
                  title="Mention this order in your message">
            <div className="order__row">
              <span className="order__id">#{o.id}</span>
              <span className="order__total">{formatMoney(o.total)}</span>
            </div>
            <div className="order__items">{o.item_names.join(", ") || "—"}</div>
            <div className="order__row small">
              <span className="muted nowrap">{formatDate(o.placed_at)}</span>
              <span className="order__badges">
                {o.status === "cancelled" && <Badge tone="gray">Cancelled</Badge>}
                <Badge tone={SHIP_TONES[o.shipment_status] ?? "gray"}>{humanize(o.shipment_status)}</Badge>
              </span>
            </div>
          </button>
        </li>
      ))}
    </ul>
  );
}
