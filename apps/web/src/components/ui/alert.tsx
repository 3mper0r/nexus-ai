import type { ReactNode } from "react";

type Tone = "danger" | "warning" | "info" | "success";

const tones: Record<Tone, string> = {
  danger: "border-danger/30 bg-danger/10 text-danger",
  warning: "border-warning/30 bg-warning/10 text-warning",
  info: "border-border-strong bg-surface-raised text-foreground",
  success: "border-success/30 bg-success/10 text-success",
};

/** A message box. Errors and warnings are announced (role="alert"); info is not. */
export function Alert({
  tone = "danger",
  title,
  children,
  requestId,
}: {
  tone?: Tone;
  title: string;
  children?: ReactNode;
  requestId?: string | null;
}) {
  const urgent = tone === "danger" || tone === "warning";
  return (
    <div role={urgent ? "alert" : "status"} className={`rounded-card border p-4 text-sm ${tones[tone]}`}>
      <p className="font-medium">{title}</p>
      {children && <div className="mt-1 opacity-90">{children}</div>}
      {requestId && <p className="mt-2 font-mono text-xs opacity-75">Reference: {requestId}</p>}
    </div>
  );
}
