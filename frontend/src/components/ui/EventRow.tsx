import type { StreamEventPayload } from "@/types";
import { formatRelativeTime } from "@/lib/formatRelativeTime";

function toneForEvent(eventType: string): string {
  if (eventType === "error") return "border-l-red-500/70 bg-red-500/5";
  if (eventType === "sandbox_log") return "border-l-emerald-500/50";
  if (eventType === "thinking" || eventType === "output")
    return "border-l-accent/60";
  return "border-l-slate-600";
}

export function EventRow({
  event,
  compact = false,
}: {
  event: StreamEventPayload;
  compact?: boolean;
}) {
  const rel = formatRelativeTime(event.timestamp);
  return (
    <div
      className={`rounded-r-md border border-l-4 border-y border-r border-surface-border py-2 pl-3 pr-2 transition-[border-color,box-shadow,transform] duration-200 motion-reduce:transition-none hover:-translate-y-px hover:border-surface-border/90 hover:shadow-sm ${toneForEvent(event.event_type)}`}
    >
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-[11px]">
        <time
          className="shrink-0 font-mono text-slate-500"
          dateTime={event.timestamp}
          title={new Date(event.timestamp).toLocaleString()}
        >
          {rel}
        </time>
        <span className="font-mono font-semibold uppercase text-accent/90">
          {event.stage}
        </span>
        <span className="font-mono text-slate-400">{event.event_type}</span>
        {event.job_id && !compact && (
          <span className="ml-auto font-mono text-[10px] text-slate-600 truncate max-w-[140px]">
            {event.job_id.slice(0, 12)}…
          </span>
        )}
      </div>
    </div>
  );
}
