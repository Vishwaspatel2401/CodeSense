import type { StreamEventPayload } from "@/types";

function formatData(data: Record<string, unknown>): string {
  const msg = data.message;
  if (typeof msg === "string") return msg;
  try {
    return JSON.stringify(data, null, 2);
  } catch {
    return String(data);
  }
}

export function ThinkingStream({ events }: { events: StreamEventPayload[] }) {
  const lines = events.filter(
    (e) =>
      e.event_type === "thinking" ||
      e.event_type === "output" ||
      e.event_type === "error",
  );

  if (lines.length === 0) {
    return (
      <p className="text-slate-500 text-sm italic">
        No agent thoughts yet — connect to live stream or wait for the run.
      </p>
    );
  }

  return (
    <ul className="space-y-2 max-h-72 overflow-y-auto font-mono text-xs">
      {lines.map((e, i) => (
        <li
          key={`${e.timestamp}-${i}`}
          className="border-l-2 border-surface-border pl-3 py-1 text-slate-300 whitespace-pre-wrap break-words"
        >
          <span className="text-accent/90 font-semibold uppercase text-[10px]">
            {e.stage}
          </span>{" "}
          <span className="text-slate-500">{e.event_type}</span>
          <div className="text-slate-400 mt-0.5">{formatData(e.data)}</div>
        </li>
      ))}
    </ul>
  );
}
