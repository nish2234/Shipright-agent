import type { ReactNode } from "react";
import { Icon, type IconName } from "./Icon";

export function EmptyState({ title, children, icon = "parcel" }: { title: string; children?: ReactNode; icon?: IconName }) {
  return (
    <div className="empty">
      <div className="empty__icon"><Icon name={icon} size={26} /></div>
      <div className="empty__title">{title}</div>
      {children && <div className="empty__body">{children}</div>}
    </div>
  );
}
