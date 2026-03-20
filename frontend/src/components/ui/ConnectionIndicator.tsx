import { Radio } from "lucide-react";

export function ConnectionIndicator({
  connected,
  error,
  label = "Live stream",
  className = "",
}: {
  connected: boolean;
  error: string | null;
  label?: string;
  className?: string;
}) {
  return (
    <div
      className={`inline-flex flex-wrap items-center gap-2 rounded-lg border border-surface-border bg-surface-card/90 px-3 py-2 text-sm shadow-panel backdrop-blur-sm transition-[border-color,box-shadow] duration-layout ${connected ? "border-accent/30 shadow-accent-glow" : ""} ${className}`}
      role="status"
      aria-live="polite"
    >
      <Radio
        className={`h-4 w-4 shrink-0 transition-[filter,color] duration-layout ${connected ? "animate-pulse-soft text-accent drop-shadow-[0_0_8px_rgba(45,212,191,0.45)]" : "text-slate-600"}`}
        aria-hidden
      />
      <span className="text-slate-400">
        {label}:{" "}
        <strong className={connected ? "text-accent" : "text-slate-500"}>
          {connected ? "connected" : "disconnected"}
        </strong>
      </span>
      {error && (
        <span className="text-xs text-amber-500" title={error}>
          {error}
        </span>
      )}
    </div>
  );
}
