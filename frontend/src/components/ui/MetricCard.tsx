import type { ReactNode } from "react";

export function MetricCard({
  label,
  value,
  hint,
  icon,
  variant = "default",
  className = "",
}: {
  label: string;
  value: ReactNode;
  hint?: string;
  icon?: ReactNode;
  variant?: "default" | "accent" | "muted";
}) {
  const border =
    variant === "accent"
      ? "border-accent/40 bg-accent/5"
      : variant === "muted"
        ? "border-surface-border/80 bg-surface/40"
        : "border-surface-border bg-surface-card";

  return (
    <div
      className={`card-interactive rounded-xl border p-4 shadow-panel motion-reduce:transform-none motion-reduce:hover:translate-y-0 ${border} ${className}`}
      role="group"
      aria-label={label}
    >
      <div className="flex items-start justify-between gap-2">
        <p className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
          {label}
        </p>
        {icon && (
          <span className="text-slate-500 shrink-0" aria-hidden>
            {icon}
          </span>
        )}
      </div>
      <p className="mt-1 text-2xl font-semibold tabular-nums text-white">
        {value}
      </p>
      {hint && (
        <p className="mt-1 text-xs text-slate-500 leading-snug">{hint}</p>
      )}
    </div>
  );
}
