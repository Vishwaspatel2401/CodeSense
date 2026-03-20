import { useEffect, useRef } from "react";
import { Header } from "@/components/Header";
import { JobList } from "@/components/JobList";
import { useJobs } from "@/hooks/useJobs";
import { useJobEventStream } from "@/hooks/useEventSource";
import { Radio } from "lucide-react";

export function Dashboard() {
  const { jobs, total, loading, err, refresh } = useJobs(4000);
  const { events, connected, error: sseErr } = useJobEventStream(null);
  const prevLen = useRef(0);

  useEffect(() => {
    if (events.length <= prevLen.current) return;
    prevLen.current = events.length;
    const last = events[events.length - 1];
    if (last?.event_type === "job_created") {
      void refresh();
    }
  }, [events, refresh]);

  const passCount = jobs.filter(
    (j) => j.workflow_success === true && j.status === "completed",
  ).length;
  const failCount = jobs.filter(
    (j) =>
      j.status === "completed" &&
      (j.workflow_success === false || j.final_status === "FAIL"),
  ).length;

  return (
    <div className="min-h-screen pb-16">
      <Header />
      <main className="max-w-6xl mx-auto px-4 py-8 space-y-8">
        <section className="rounded-xl border border-surface-border bg-surface-card p-6">
          <h2 className="text-lg font-semibold text-white mb-2">Flow</h2>
          <ol className="text-sm text-slate-400 space-y-1 list-decimal list-inside">
            <li>
              GitHub sends <code className="text-accent">issue_comment</code>{" "}
              webhook when someone comments <code className="text-accent">@CodeSense</code>{" "}
              on a PR.
            </li>
            <li>
              Backend enqueues a job: <strong>Hunter</strong> (scope) →{" "}
              <strong>Coder</strong> (patch) → <strong>Evaluator</strong> (Docker tests).
            </li>
            <li>
              After PASS, <strong>draft PR</strong> + <strong>summary comment</strong>{" "}
              on the original PR.
            </li>
          </ol>
        </section>

        <section className="flex flex-wrap items-center gap-4 text-sm">
          <div className="flex items-center gap-2 px-3 py-1.5 rounded-lg bg-surface-card border border-surface-border">
            <Radio
              className={`w-4 h-4 ${connected ? "text-emerald-400" : "text-slate-600"}`}
            />
            <span className="text-slate-400">
              Live SSE: {connected ? "connected" : "disconnected"}
            </span>
            {sseErr && (
              <span className="text-amber-500 text-xs ml-2">{sseErr}</span>
            )}
          </div>
          <div className="text-slate-500">
            Runs tracked: <strong className="text-slate-300">{total}</strong>
            {total > 0 && (
              <span className="ml-2">
                · pass <span className="text-emerald-400">{passCount}</span> · fail{" "}
                <span className="text-red-400">{failCount}</span>
              </span>
            )}
          </div>
        </section>

        {err && (
          <p className="text-red-400 text-sm">
            {err} — start API:{" "}
            <code className="text-slate-500">uvicorn app.main:app --reload</code>
          </p>
        )}

        {loading && !jobs.length ? (
          <p className="text-slate-500">Loading jobs…</p>
        ) : (
          <JobList jobs={jobs} />
        )}
      </main>
    </div>
  );
}
