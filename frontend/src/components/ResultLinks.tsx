import { ExternalLink } from "lucide-react";
import type { JobSummary } from "@/types";

export function ResultLinks({ job }: { job: JobSummary | null }) {
  if (!job) return null;

  const done =
    job.status === "completed" || job.status === "failed";
  if (!done && !job.draft_pr_url && !job.comment_url) {
    return (
      <p className="text-slate-500 text-sm">
        GitHub links appear after reporting finishes.
      </p>
    );
  }

  return (
    <div className="space-y-3">
      {job.workflow_success === true && (
        <p className="text-emerald-400 text-sm font-medium">
          Evaluator passed — draft PR and PR comment were attempted.
        </p>
      )}
      {job.workflow_success === false && job.status === "completed" && (
        <p className="text-amber-400 text-sm">
          Workflow finished without PASS (check evaluator logs and final
          status).
        </p>
      )}
      <ul className="space-y-2">
        {job.draft_pr_url && (
          <li>
            <a
              href={job.draft_pr_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-2 text-accent hover:underline"
            >
              <ExternalLink className="w-4 h-4" />
              Draft PR
            </a>
          </li>
        )}
        {job.comment_url && (
          <li>
            <a
              href={job.comment_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-2 text-accent hover:underline"
            >
              <ExternalLink className="w-4 h-4" />
              Summary comment on original PR
            </a>
          </li>
        )}
        {!job.draft_pr_url && !job.comment_url && done && (
          <li className="text-slate-500 text-sm">
            No GitHub URLs recorded (token/permissions or early failure).
          </li>
        )}
      </ul>
      {job.pr_comment_posted === false && done && (
        <p className="text-xs text-red-400">Comment was not posted.</p>
      )}
    </div>
  );
}
