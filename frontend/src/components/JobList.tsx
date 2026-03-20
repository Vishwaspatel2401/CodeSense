import { JobCard } from "./JobCard";
import type { JobSummary } from "@/types";
import { useMemo, useState } from "react";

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
      <p className="text-slate-500 text-sm py-8 text-center">
        No webhook runs yet. Trigger CodeSense with a PR comment containing{" "}
        <code className="text-accent">@CodeSense</code>.
      </p>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-xs text-slate-500">Repo</label>
        <select
          value={filterRepo}
          onChange={(e) => setFilterRepo(e.target.value)}
          className="text-sm bg-surface-card border border-surface-border rounded-lg px-3 py-1.5 text-slate-200"
        >
          <option value="">All repos</option>
          {repos.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
        <span className="text-xs text-slate-600">
          {filtered.length} run{filtered.length === 1 ? "" : "s"}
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
