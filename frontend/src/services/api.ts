import type { JobDetail, JobsListResponse } from "@/types";

const json = async <T>(res: Response): Promise<T> => {
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status} ${res.statusText}: ${text}`);
  }
  return res.json() as Promise<T>;
};

export async function fetchJobs(
  skip = 0,
  limit = 100,
): Promise<JobsListResponse> {
  const res = await fetch(`/api/jobs?skip=${skip}&limit=${limit}`);
  return json<JobsListResponse>(res);
}

export async function fetchJob(requestId: string): Promise<JobDetail> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(requestId)}`);
  return json<JobDetail>(res);
}

export async function fetchRepos(): Promise<{ repos: string[] }> {
  const res = await fetch("/api/repos");
  return json<{ repos: string[] }>(res);
}
