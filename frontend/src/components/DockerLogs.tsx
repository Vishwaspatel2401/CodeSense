import type { StreamEventPayload } from "@/types";

export function DockerLogs({ events }: { events: StreamEventPayload[] }) {
  const logs = events.filter((e) => e.event_type === "sandbox_log");

  if (logs.length === 0) {
    return (
      <p className="text-slate-500 text-sm">
        Evaluator Docker output will appear here when tests run.
      </p>
    );
  }

  return (
    <div className="space-y-4 max-h-96 overflow-y-auto">
      {logs.map((e, i) => {
        const d = e.data;
        const success = d.success === true;
        return (
          <div
            key={`${e.timestamp}-${i}`}
            className={`rounded-lg border p-3 text-xs font-mono ${
              success
                ? "border-emerald-500/30 bg-emerald-500/5"
                : "border-red-500/30 bg-red-500/5"
            }`}
          >
            <div className="flex flex-wrap gap-2 text-slate-400 mb-2">
              <span>{success ? "PASS" : "FAIL"}</span>
              {typeof d.exit_code === "number" && (
                <span>exit {d.exit_code}</span>
              )}
              {typeof d.duration_ms === "number" && (
                <span>{Math.round(d.duration_ms)} ms</span>
              )}
              {typeof d.error_type === "string" && (
                <span className="text-amber-400">{d.error_type}</span>
              )}
            </div>
            {typeof d.stdout === "string" && d.stdout.length > 0 && (
              <pre className="text-slate-300 whitespace-pre-wrap break-words mb-2">
                stdout:\n{d.stdout}
              </pre>
            )}
            {typeof d.stderr === "string" && d.stderr.length > 0 && (
              <pre className="text-red-300/90 whitespace-pre-wrap break-words">
                stderr:\n{d.stderr}
              </pre>
            )}
          </div>
        );
      })}
    </div>
  );
}
