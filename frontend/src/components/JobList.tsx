import { JobCard } from "./JobCard";
import type { JobSummary } from "@/types";
import { useMemo, useState } from "react";
import { EmptyState } from "@/components/ui/EmptyState";
import { GitBranch } from "lucide-react";

export function JobList({ jobs }: { jobs: JobSummary[] }) {
  const [filterRepo, setFilterRepo] = useState("");

  const repos = useMemo(() => {
    const s = new Set(jobs.map((j) => j.repo_full_name));
    return [...s].sort();
  }, [jobs]);

  const filtered = useMemo(() => {
    if (!filterRepo.trim()) return jobs;
    return jobs.filter((j) => j.repo_full_name === filterRepo);
  }, [jobs, filterRepo]);

  if (jobs.length === 0) {
    return (
      <EmptyState
        icon={<GitBranch className="h-10 w-10 opacity-50" />}
        title="No runs yet"
        description={
          <>
            Trigger CodeSense with a PR comment containing{" "}
            <code className="rounded bg-slate-800 px-1 py-0.5 text-accent">
              @CodeSense
            </code>
            . New jobs will appear here and in the live activity feed.
          </>
        }
      />
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor="job-repo-filter" className="text-xs text-slate-500">
          Repository
        </label>
        <select
          id="job-repo-filter"
          value={filterRepo}
          onChange={(e) => setFilterRepo(e.target.value)}
          className="focus-ring rounded-lg border border-surface-border bg-surface-card px-3 py-1.5 text-sm text-slate-200"
        >
          <option value="">All repositories</option>
          {repos.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
        <span className="text-xs text-slate-600" aria-live="polite">
          {filtered.length} run{filtered.length === 1 ? "" : "s"}
          {filterRepo ? ` in ${filterRepo}` : ""}
        </span>
      </div>
      <ul className="grid gap-3 sm:grid-cols-2">
        {filtered.map((j) => (
          <li key={j.request_id}>
            <JobCard job={j} />
          </li>
        ))}
      </ul>
    </div>
  );
}
