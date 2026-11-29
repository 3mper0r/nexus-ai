/** Shared class names for the small component system (M5). Tailwind only. */

type Variant = "primary" | "secondary" | "ghost" | "danger";
type Size = "sm" | "md";

const base =
  "inline-flex items-center justify-center gap-2 rounded-md font-medium transition-colors " +
  "disabled:cursor-not-allowed disabled:opacity-50 min-h-9";

const variants: Record<Variant, string> = {
  primary: "bg-accent text-on-accent hover:bg-accent-strong",
  secondary:
    "border border-border-strong text-foreground hover:border-accent/60 hover:bg-surface-raised",
  ghost: "text-muted hover:bg-surface-raised hover:text-foreground",
  danger: "border border-danger/40 text-danger hover:bg-danger/10",
};

const sizes: Record<Size, string> = {
  sm: "px-2.5 py-1 text-xs min-h-8",
  md: "px-4 py-2 text-sm",
};

export function buttonClasses(variant: Variant = "primary", size: Size = "md"): string {
  return `${base} ${variants[variant]} ${sizes[size]}`;
}

export const inputClasses =
  "block w-full rounded-md border border-border-strong bg-canvas px-3 py-2 text-sm text-foreground " +
  "placeholder:text-muted/70 focus:border-accent focus:outline-none focus-visible:ring-2 " +
  "focus-visible:ring-accent/50 aria-[invalid=true]:border-danger";

export const cardClasses = "rounded-card border border-border bg-surface";
