import { useEffect, useMemo, useRef } from "react";
import { Header } from "@/components/Header";
import { JobList } from "@/components/JobList";
import { useJobs } from "@/hooks/useJobs";
import { useJobEventStream } from "@/hooks/useEventSource";
import {
  ConnectionIndicator,
  EventRow,
  MetricCard,
} from "@/components/ui";
import { DASHBOARD_LIST_REFRESH_EVENTS } from "@/constants/sseRefresh";
import {
  Activity,
  BarChart3,
  CheckCircle2,
  Layers,
  ListOrdered,
  PlayCircle,
  XCircle,
} from "lucide-react";

export function Dashboard() {
  const { jobs, total, loading, err, refresh } = useJobs(12000);
  const { events, connected, error: sseErr } = useJobEventStream(null);
  const prevLen = useRef(0);

  useEffect(() => {
    if (events.length <= prevLen.current) return;
    const newEvents = events.slice(prevLen.current);
    prevLen.current = events.length;
    const shouldRefresh = newEvents.some((e) =>
      DASHBOARD_LIST_REFRESH_EVENTS.has(e.event_type),
    );
    if (shouldRefresh) void refresh();
  }, [events, refresh]);

  const metrics = useMemo(() => {
    const running = jobs.filter((j) => j.status === "running").length;
    const queued = jobs.filter((j) => j.status === "queued").length;
    const pass = jobs.filter(
      (j) => j.workflow_success === true && j.status === "completed",
    ).length;
    const fail = jobs.filter(
      (j) =>
        j.status === "completed" &&
        j.final_status !== "UNVERIFIED" &&
        (j.workflow_success === false || j.final_status === "FAIL"),
    ).length;
    return { running, queued, pass, fail };
  }, [jobs]);

  const stageCounts = useMemo(() => {
    const m = new Map<string, number>();
    for (const j of jobs) {
      const s = j.current_stage || "unknown";
      m.set(s, (m.get(s) ?? 0) + 1);
    }
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [jobs]);

  const recentEvents = useMemo(() => {
    return [...events].slice(-24).reverse();
  }, [events]);

  return (
    <div className="min-h-screen pb-16">
      <Header />
      <main className="mx-auto max-w-6xl space-y-8 px-4 py-8">
        <div className="flex animate-fade-in-up flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <h2 className="bg-gradient-to-r from-white to-slate-400 bg-clip-text text-2xl font-semibold tracking-tight text-transparent">
              Operations
            </h2>
            <p className="mt-1 max-w-xl text-sm text-slate-400">
              Live view of webhook-triggered runs, agent stages, and stream
              activity. The job list refreshes when important events arrive over
              SSE; a slow poll backs up state if you miss an event.
            </p>
          </div>
          <ConnectionIndicator connected={connected} error={sseErr} />
        </div>

        <section
          className="animate-in-stagger grid gap-3 sm:grid-cols-2 lg:grid-cols-5"
          aria-label="Run metrics"
        >
          <MetricCard
            label="Total runs"
            value={total}
            hint="Recorded jobs in the store"
            icon={<Layers className="h-4 w-4" />}
          />
          <MetricCard
            label="Active"
            value={metrics.running}
            hint="Status: running"
            variant="accent"
            icon={<PlayCircle className="h-4 w-4 text-accent" />}
          />
          <MetricCard
            label="Queued"
            value={metrics.queued}
            hint="Waiting for worker"
            icon={<ListOrdered className="h-4 w-4 text-amber-400" />}
          />
          <MetricCard
            label="Pass"
            value={metrics.pass}
            hint="Completed with workflow success"
            icon={<CheckCircle2 className="h-4 w-4 text-emerald-400" />}
          />
          <MetricCard
            label="Fail"
            value={metrics.fail}
            hint="Completed without pass / FAIL"
            icon={<XCircle className="h-4 w-4 text-red-400" />}
          />
        </section>

        <div className="animate-fade-in-up grid gap-6 lg:grid-cols-3 [animation-delay:120ms] [animation-fill-mode:both]">
          <section
            className="rounded-xl border border-surface-border bg-surface-card p-5 shadow-panel transition-[box-shadow,border-color] duration-layout lg:col-span-2 hover:border-accent/20 hover:shadow-panel-lg"
            aria-labelledby="activity-heading"
          >
            <div className="mb-4 flex items-center gap-2">
              <Activity
                className={`h-5 w-5 text-accent transition-transform duration-layout ${connected ? "animate-pulse-soft" : ""}`}
                aria-hidden
              />
              <h3
                id="activity-heading"
                className="text-sm font-semibold text-white"
              >
                Live activity
              </h3>
              <span className="text-xs text-slate-500">
                Last {recentEvents.length} events (newest first)
              </span>
            </div>
            <div
              className="max-h-[min(420px,55vh)] space-y-2 overflow-y-auto rounded-lg border border-surface-border/80 bg-surface/50 p-2"
              role="log"
              aria-live="polite"
              aria-relevant="additions"
            >
              {recentEvents.length === 0 ? (
                <p className="px-2 py-6 text-center text-sm text-slate-500">
                  {connected
                    ? "Waiting for events… trigger a run or open a job detail page."
                    : "Connect the API to see the live event stream."}
                </p>
              ) : (
                recentEvents.map((e, i) => (
                  <EventRow key={`${e.timestamp}-${e.job_id}-${i}`} event={e} />
                ))
              )}
            </div>
          </section>

          <aside className="space-y-4">
            <section
              className="rounded-xl border border-surface-border bg-surface-card p-5 shadow-panel transition-[box-shadow,border-color] duration-layout hover:border-accent/15 hover:shadow-panel-lg"
              aria-labelledby="stages-heading"
            >
              <div className="mb-3 flex items-center gap-2">
                <BarChart3 className="h-4 w-4 text-slate-400" aria-hidden />
                <h3
                  id="stages-heading"
                  className="text-sm font-semibold text-white"
                >
                  By current stage
                </h3>
              </div>
              {stageCounts.length === 0 ? (
                <p className="text-sm text-slate-500">No jobs to summarize.</p>
              ) : (
                <ul className="space-y-2 text-sm">
                  {stageCounts.map(([stage, count]) => (
                    <li
                      key={stage}
                      className="flex items-center justify-between gap-2 font-mono text-xs"
                    >
                      <span className="truncate text-slate-300">{stage}</span>
                      <span className="tabular-nums text-slate-500">{count}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <details className="group rounded-xl border border-surface-border bg-surface/40 transition-[background-color,box-shadow] duration-layout open:bg-surface-card open:shadow-panel open:ring-1 open:ring-accent/10">
              <summary className="cursor-pointer list-none rounded-xl px-5 py-4 text-sm font-medium text-slate-200 transition-colors marker:content-none hover:text-white [&::-webkit-details-marker]:hidden">
                <span className="flex items-center justify-between gap-2">
                  How the pipeline works
                  <span className="text-xs font-normal text-slate-500 group-open:hidden">
                    Show
                  </span>
                  <span className="hidden text-xs font-normal text-slate-500 group-open:inline">
                    Hide
                  </span>
                </span>
              </summary>
              <ol className="list-decimal space-y-2 border-t border-surface-border px-5 py-4 pl-9 text-sm text-slate-400">
                <li>
                  GitHub sends an{" "}
                  <code className="text-accent">issue_comment</code> webhook when
                  someone comments{" "}
                  <code className="text-accent">@CodeSense</code> on a PR.
                </li>
                <li>
                  Backend enqueues a job: <strong>Hunter</strong> (scope) →{" "}
                  <strong>Coder</strong> (patch) →{" "}
                  <strong>Evaluator</strong> (Docker tests).
                </li>
                <li>
                  After PASS, a <strong>draft PR</strong> and{" "}
                  <strong>summary comment</strong> on the original PR are
                  attempted.
                </li>
              </ol>
            </details>
          </aside>
        </div>

        {err && (
          <p className="text-sm text-red-400" role="alert">
            {err} — start API:{" "}
            <code className="text-slate-500">uvicorn app.main:app --reload</code>
          </p>
        )}

        <section aria-labelledby="runs-heading">
          <h3
            id="runs-heading"
            className="mb-4 text-sm font-semibold uppercase tracking-wider text-slate-500"
          >
            All runs
          </h3>
          {loading && !jobs.length ? (
            <p className="text-slate-500">Loading jobs…</p>
          ) : (
            <JobList jobs={jobs} />
          )}
        </section>
      </main>
    </div>
  );
}
