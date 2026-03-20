import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Header } from "@/components/Header";
import { AgentView } from "@/components/AgentView";
import { fetchJob } from "@/services/api";
import { useJobEventStream } from "@/hooks/useEventSource";
import type { JobDetail, StreamEventPayload } from "@/types";
import { ArrowLeft, Radio } from "lucide-react";

async function fetchJobEvents(requestId: string): Promise<StreamEventPayload[]> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(requestId)}/events`);
  if (!res.ok) return [];
  const data = (await res.json()) as { events: StreamEventPayload[] };
  return data.events ?? [];
}

export function JobDetail() {
  const { requestId = "" } = useParams<{ requestId: string }>();
  const [job, setJob] = useState<JobDetail | null>(null);
  const [historical, setHistorical] = useState<StreamEventPayload[]>([]);
  const [loadErr, setLoadErr] = useState<string | null>(null);

  const { events: live, connected, error: sseErr } = useJobEventStream(
    requestId || null,
  );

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
    const id = window.setInterval(() => {
      void fetchJob(requestId)
        .then(setJob)
        .catch(() => {});
    }, 3000);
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
        <p className="p-8 text-red-400">{loadErr}</p>
        <Link to="/" className="text-accent px-8 inline-flex items-center gap-2">
          <ArrowLeft className="w-4 h-4" /> Back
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

  return (
    <div className="min-h-screen pb-16">
      <Header />
      <main className="max-w-6xl mx-auto px-4 py-6 space-y-6">
        <Link
          to="/"
          className="inline-flex items-center gap-2 text-sm text-slate-400 hover:text-accent"
        >
          <ArrowLeft className="w-4 h-4" />
          All runs
        </Link>

        <div className="rounded-xl border border-surface-border bg-surface-card p-6 space-y-2">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="text-lg font-semibold text-white font-mono">
              {job.request_id}
            </h2>
            <span className="flex items-center gap-1 text-xs text-slate-500">
              <Radio
                className={`w-3 h-3 ${connected ? "text-emerald-400" : "text-slate-600"}`}
              />
              SSE {connected ? "on" : "off"}
            </span>
          </div>
          {sseErr && <p className="text-xs text-amber-500">{sseErr}</p>}
          <p className="text-slate-400 text-sm">
            <strong className="text-slate-200">{job.repo_full_name}</strong> · PR #
            {job.pr_number} · {job.status} · stage{" "}
            <code>{job.current_stage}</code> ·{" "}
            <code className="text-accent">{job.final_status}</code>
          </p>
        </div>

        <AgentView job={job} events={events} />
      </main>
    </div>
  );
}
