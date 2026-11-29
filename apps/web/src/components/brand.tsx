export function NexusMark({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 2 21 7v10l-9 5-9-5V7l9-5Z" stroke="currentColor" strokeWidth="1.5" className="text-accent" />
      <circle cx="12" cy="12" r="2.5" className="fill-accent" />
      <path
        d="M12 9.5V5M14.2 13.2 18 15.5M9.8 13.2 6 15.5"
        stroke="currentColor"
        strokeWidth="1.5"
        className="text-accent/70"
      />
    </svg>
  );
}
