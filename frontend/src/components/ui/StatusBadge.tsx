const VARIANTS: Record<
  string,
  { label: string; className: string }
> = {
  queued: {
    label: "Queued",
    className:
      "bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30",
  },
  running: {
    label: "Running",
    className: "bg-blue-500/15 text-blue-300 ring-1 ring-blue-500/30",
  },
  completed: {
    label: "Completed",
    className:
      "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/30",
  },
  failed: {
    label: "Failed",
    className: "bg-red-500/15 text-red-300 ring-1 ring-red-500/30",
  },
};

function normalizeStatus(status: string): string {
  return status.toLowerCase();
}

export function StatusBadge({
  status,
  className = "",
}: {
  status: string;
  className?: string;
}) {
  const key = normalizeStatus(status);
  const v = VARIANTS[key] ?? {
    label: status,
    className:
      "bg-slate-700/50 text-slate-300 ring-1 ring-surface-border",
  };

  return (
    <span
      className={`inline-flex items-center rounded-md px-2 py-0.5 text-xs font-medium capitalize ${v.className} ${className}`}
    >
      {v.label}
    </span>
  );
}
