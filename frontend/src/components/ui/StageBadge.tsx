export function StageBadge({
  stage,
  className = "",
}: {
  stage: string;
  className?: string;
}) {
  return (
    <span
      className={`inline-flex items-center rounded-md bg-slate-800/80 px-2 py-0.5 font-mono text-[11px] font-medium uppercase tracking-wide text-slate-300 ring-1 ring-surface-border ${className}`}
      title="Current pipeline stage"
    >
      {stage || "—"}
    </span>
  );
}
