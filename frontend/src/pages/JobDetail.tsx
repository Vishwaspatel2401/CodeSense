import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Header } from "@/components/Header";
import { AgentView } from "@/components/AgentView";
import { fetchJob } from "@/services/api";
import { useJobEventStream } from "@/hooks/useEventSource";
import type { JobDetail, StreamEventPayload } from "@/types";
import { ArrowLeft } from "lucide-react";
import {
  ConnectionIndicator,
  StatusBadge,
  StageBadge,
} from "@/components/ui";
import { JOB_DETAIL_REFETCH_EVENTS } from "@/constants/sseRefresh";
import { formatRelativeTime } from "@/lib/formatRelativeTime";

async function fetchJobEvents(
  requestId: string,
): Promise<StreamEventPayload[]> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(requestId)}/events`);
  if (!res.ok) return [];
  const data = (await res.json()) as { events: StreamEventPayload[] };
  return data.events ?? [];
}

const SAFETY_POLL_MS = 30000;

export function JobDetail() {
  const { requestId = "" } = useParams<{ requestId: string }>();
  const [job, setJob] = useState<JobDetail | null>(null);
  const [historical, setHistorical] = useState<StreamEventPayload[]>([]);
  const [loadErr, setLoadErr] = useState<string | null>(null);

  const { events: live, connected, error: sseErr } = useJobEventStream(
    requestId || null,
  );
  const processedLiveLen = useRef(0);

  useEffect(() => {
    processedLiveLen.current = 0;
  }, [requestId]);

  useEffect(() => {
    if (!requestId) return;
    let cancelled = false;
    setLoadErr(null);
    void fetchJob(requestId)
      .then((j) => {
        if (!cancelled) setJob(j);
      })
      .catch((e: unknown) => {
        if (!cancelled)
          setLoadErr(e instanceof Error ? e.message : "Failed to load job");
      });
    void fetchJobEvents(requestId).then((ev) => {
      if (!cancelled) setHistorical(ev);
    });
    return () => {
      cancelled = true;
    };
  }, [requestId]);

  useEffect(() => {
    if (!requestId) return;
    if (live.length <= processedLiveLen.current) return;
    const batch = live.slice(processedLiveLen.current);
    processedLiveLen.current = live.length;
    const shouldRefetch = batch.some(
      (e) =>
        e.job_id === requestId &&
        JOB_DETAIL_REFETCH_EVENTS.has(e.event_type),
    );
    if (!shouldRefetch) return;
    void fetchJob(requestId)
      .then(setJob)
      .catch(() => {});
  }, [live, requestId]);

  useEffect(() => {
    if (!requestId) return;
    const id = window.setInterval(() => {
      void fetchJob(requestId)
        .then(setJob)
        .catch(() => {});
    }, SAFETY_POLL_MS);
    return () => window.clearInterval(id);
  }, [requestId]);

  const events = useMemo(() => {
    const seen = new Set<string>();
    const out: StreamEventPayload[] = [];
    for (const e of [...historical, ...live]) {
      const k = `${e.timestamp}|${e.stage}|${e.event_type}|${JSON.stringify(e.data)}`;
      if (seen.has(k)) continue;
      seen.add(k);
      out.push(e);
    }
    return out;
  }, [historical, live]);

  if (!requestId) {
    return (
      <div>
        <Header />
        <p className="p-8 text-slate-500">Missing job id.</p>
      </div>
    );
  }

  if (loadErr && !job) {
    return (
      <div>
        <Header />
        <p className="p-8 text-red-400" role="alert">
          {loadErr}
        </p>
        <Link
          to="/"
          className="inline-flex items-center gap-2 px-8 text-accent"
        >
          <ArrowLeft className="h-4 w-4" /> Back
        </Link>
      </div>
    );
  }

  if (!job) {
    return (
      <div>
        <Header />
        <p className="p-8 text-slate-500">Loading…</p>
      </div>
    );
  }

  const createdRel = formatRelativeTime(job.created_at);
  const updatedRel = formatRelativeTime(job.updated_at);

  return (
    <div className="min-h-screen pb-16">
      <Header />
      <main className="mx-auto max-w-6xl space-y-6 px-4 py-6">
        <Link
          to="/"
          className="focus-ring inline-flex items-center gap-2 rounded-md text-sm text-slate-400 hover:text-accent"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden />
          All runs
        </Link>

        <header className="sticky top-16 z-[15] -mx-4 border-b border-surface-border bg-surface/95 px-4 py-4 shadow-panel backdrop-blur-md transition-[box-shadow,border-color,background-color] duration-layout sm:mx-0 sm:rounded-xl sm:border hover:border-accent/20 hover:shadow-panel-lg">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
            <div className="min-w-0 space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="font-mono text-lg font-semibold text-white sm:text-xl">
                  {job.request_id}
                </h1>
                <StatusBadge status={job.status} />
                <StageBadge stage={job.current_stage} />
              </div>
              <p className="text-sm text-slate-300">
                <span className="font-medium text-white">
                  {job.repo_full_name}
                </span>{" "}
                · PR #{job.pr_number}
              </p>
              <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500">
                <span>
                  Created{" "}
                  <time dateTime={job.created_at} title={job.created_at}>
                    {createdRel}
                  </time>
                </span>
                <span>
                  Updated{" "}
                  <time dateTime={job.updated_at} title={job.updated_at}>
                    {updatedRel}
                  </time>
                </span>
                <span className="font-mono text-slate-400">
                  Outcome: {job.final_status || "—"}
                </span>
              </div>
              {job.error_message && (
                <p
                  className="rounded-md border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-300"
                  role="alert"
                >
                  {job.error_message}
                </p>
              )}
            </div>
            <div className="flex shrink-0 flex-col gap-2 sm:flex-row sm:items-start">
              <ConnectionIndicator
                connected={connected}
                error={sseErr}
                label="Job stream"
              />
            </div>
          </div>
        </header>

        <AgentView job={job} events={events} />
      </main>
    </div>
  );
}
