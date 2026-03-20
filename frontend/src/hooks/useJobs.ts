import { useCallback, useEffect, useState } from "react";
import { fetchJobs } from "@/services/api";
import type { JobSummary, JobsListResponse } from "@/types";

export function useJobs(pollMs: number | null = 4000) {
  const [data, setData] = useState<JobsListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setErr(null);
      const r = await fetchJobs(0, 100);
      setData(r);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to load jobs");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    if (pollMs == null || pollMs <= 0) return;
    const id = window.setInterval(() => void refresh(), pollMs);
    return () => window.clearInterval(id);
  }, [refresh, pollMs]);

  const jobs: JobSummary[] = data?.jobs ?? [];

  return { jobs, total: data?.total ?? 0, loading, err, refresh };
}
