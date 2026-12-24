import type { StreamEventPayload } from "@/types";
import { EmptyState } from "@/components/ui/EmptyState";
import { Container } from "lucide-react";

export function DockerLogs({ events }: { events: StreamEventPayload[] }) {
  const logs = events.filter((e) => e.event_type === "sandbox_log");

  if (logs.length === 0) {
    return (
      <EmptyState
        icon={<Container className="h-8 w-8 opacity-40" />}
        title="No Docker output yet"
        description="Evaluator sandbox logs appear here when tests run."
        className="border-surface-border/60 py-8"
      />
    );
  }

  return (
    <div className="max-h-[min(28rem,55vh)] space-y-3 overflow-y-auto pr-1">
      {logs.map((e, i) => {
        const d = e.data;
        const verdict =
          typeof d.verdict === "string" ? d.verdict : d.success === true ? "PASS" : "FAIL";
        const success = verdict === "PASS";
        const unverified = verdict === "UNVERIFIED";
        return (
          <article
            key={`${e.timestamp}-${i}`}
            className={`rounded-lg border p-3 text-xs font-mono ${
              success
                ? "border-emerald-500/30 bg-emerald-500/5"
                : unverified
                  ? "border-amber-500/30 bg-amber-500/5"
                  : "border-red-500/30 bg-red-500/5"
            }`}
          >
            <div className="mb-2 flex flex-wrap gap-2 text-slate-400">
              <span className="font-semibold text-slate-300">
                {verdict}
              </span>
              {typeof d.reason === "string" && (
                <span className="text-amber-400">{d.reason}</span>
              )}
              {typeof d.exit_code === "number" && (
                <span>exit {d.exit_code}</span>
              )}
              {typeof d.duration_ms === "number" && (
                <span>{Math.round(d.duration_ms as number)} ms</span>
              )}
              {typeof d.error_type === "string" && (
                <span className="text-amber-400">{d.error_type}</span>
              )}
            </div>
            {typeof d.stdout === "string" && d.stdout.length > 0 && (
              <details className="mb-2 group/std">
                <summary className="cursor-pointer list-none text-slate-500 hover:text-slate-300 [&::-webkit-details-marker]:hidden">
                  <span className="text-slate-400 underline decoration-slate-600 underline-offset-2 group-open/std:text-accent">
                    stdout ({d.stdout.length} chars)
                  </span>
                </summary>
                <pre className="mt-2 max-h-[min(32rem,70vh)] overflow-auto whitespace-pre-wrap break-words text-slate-300 [overflow-wrap:anywhere]">
                  {d.stdout}
                </pre>
              </details>
            )}
            {typeof d.stderr === "string" && d.stderr.length > 0 && (
              <details className="group/err">
                <summary className="cursor-pointer list-none text-slate-500 hover:text-slate-300 [&::-webkit-details-marker]:hidden">
                  <span className="text-red-400/90 underline decoration-red-500/40 underline-offset-2 group-open/err:text-red-300">
                    stderr ({d.stderr.length} chars)
                  </span>
                </summary>
                <pre className="mt-2 max-h-[min(32rem,70vh)] overflow-auto whitespace-pre-wrap break-words text-red-300/90 [overflow-wrap:anywhere]">
                  {d.stderr}
                </pre>
              </details>
            )}
          </article>
        );
      })}
    </div>
  );
}
