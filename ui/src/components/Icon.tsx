const PATHS = {
  chat: "M4 5h16v11H9l-5 4z",
  review: "M4 13l3-8h10l3 8v6H4zM4 13h5l1.5 2.5h3L15 13h5",
  cases: "M4 6h16M4 12h16M4 18h10",
  evals: "M5 20V11M12 20V4M19 20v-6",
  check: "M5 12.5l4.5 4.5L19 7.5",
  hold: "M9 6v12M15 6v12",
  block: "M6.5 6.5l11 11M17.5 6.5l-11 11",
  refresh: "M20 11a8 8 0 1 0-2.3 6.2M20 5v6h-6",
  chevron: "M9 6l6 6-6 6",
  arrow: "M5 12h14M13 6l6 6-6 6",
  close: "M6 6l12 12M18 6L6 18",
  camera: "M3 8h4l2-3h6l2 3h4v11H3zM12 16.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z",
  parcel: "M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8",
} as const;

export type IconName = keyof typeof PATHS;

/** Inline line icons on a 24px grid. Decorative: always pair with text or an aria-label. */
export function Icon({ name, size = 16, className = "" }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg className={`icon ${className}`} width={size} height={size} viewBox="0 0 24 24" fill="none"
         stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"
         aria-hidden="true" focusable="false">
      <path d={PATHS[name]} />
    </svg>
  );
}
