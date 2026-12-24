import { Link } from "react-router-dom";
import { ArrowRight, GitBranch } from "lucide-react";
import type { JobSummary } from "@/types";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { StageBadge } from "@/components/ui/StageBadge";
import { formatRelativeTime } from "@/lib/formatRelativeTime";

function outcomeClass(finalStatus: string): string {
  const u = finalStatus.toUpperCase();
  if (u === "PASS" || u === "OK")
    return "text-emerald-400 ring-emerald-500/30 bg-emerald-500/10";
  if (u === "FAIL" || u === "ERROR")
    return "text-red-400 ring-red-500/30 bg-red-500/10";
  if (u === "UNVERIFIED")
    return "text-amber-400 ring-amber-500/30 bg-amber-500/10";
  return "text-slate-400 ring-surface-border bg-slate-800/50";
}

export function JobCard({ job }: { job: JobSummary }) {
  const updatedRel = formatRelativeTime(job.updated_at);

  return (
    <Link
      to={`/job/${encodeURIComponent(job.request_id)}`}
      className="card-interactive group block rounded-xl border border-surface-border bg-surface-card p-4 shadow-panel motion-reduce:transform-none motion-reduce:hover:translate-y-0 hover:border-accent/40"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <GitBranch className="h-4 w-4 shrink-0 text-slate-500" aria-hidden />
          <div className="min-w-0">
            <div className="truncate font-mono text-sm text-slate-200">
              {job.repo_full_name}
            </div>
            <div className="text-xs text-slate-500">
              PR #{job.pr_number} ·{" "}
              <span className="font-mono text-slate-400">
                {job.request_id.slice(0, 8)}…
              </span>
            </div>
          </div>
        </div>
        <ArrowRight className="h-4 w-4 shrink-0 text-slate-600 transition-[transform,color] duration-layout group-hover:translate-x-0.5 group-hover:text-accent" />
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-xs">
        <StatusBadge status={job.status} />
        <StageBadge stage={job.current_stage} />
        <span
          className={`inline-flex items-center rounded-md px-2 py-0.5 font-mono text-[11px] font-medium uppercase ring-1 ${outcomeClass(job.final_status)}`}
          title="Final evaluator / workflow outcome"
        >
          {job.final_status || "—"}
        </span>
      </div>
      <div className="mt-2 text-xs text-slate-500">
        <time dateTime={job.updated_at} title={new Date(job.updated_at).toLocaleString()}>
          Updated {updatedRel}
        </time>
      </div>
    </Link>
  );
}
