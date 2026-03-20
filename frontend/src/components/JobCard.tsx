import { Link } from "react-router-dom";
import { ArrowRight, GitBranch } from "lucide-react";
import type { JobSummary } from "@/types";

const statusColor: Record<string, string> = {
  queued: "bg-amber-500/20 text-amber-300",
  running: "bg-blue-500/20 text-blue-300",
  completed: "bg-emerald-500/20 text-emerald-300",
  failed: "bg-red-500/20 text-red-300",
};

export function JobCard({ job }: { job: JobSummary }) {
  const sc = statusColor[job.status] ?? "bg-slate-500/20 text-slate-300";

  return (
    <Link
      to={`/job/${encodeURIComponent(job.request_id)}`}
      className="block rounded-xl border border-surface-border bg-surface-card p-4 hover:border-accent/50 transition-colors group"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <GitBranch className="w-4 h-4 text-slate-500 shrink-0" />
          <div className="min-w-0">
            <div className="font-mono text-sm text-slate-200 truncate">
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
        <ArrowRight className="w-4 h-4 text-slate-600 group-hover:text-accent shrink-0" />
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-xs">
        <span className={`px-2 py-0.5 rounded-md ${sc}`}>{job.status}</span>
        <span className="px-2 py-0.5 rounded-md bg-slate-800 text-slate-400">
          {job.current_stage}
        </span>
        <span className="px-2 py-0.5 rounded-md bg-slate-800 text-slate-400">
          {job.final_status}
        </span>
      </div>
      <div className="mt-2 text-xs text-slate-500">
        {new Date(job.updated_at).toLocaleString()}
      </div>
    </Link>
  );
}
