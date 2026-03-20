/**
 * SSE event_type values that warrant refreshing the jobs list on the dashboard.
 */
export const DASHBOARD_LIST_REFRESH_EVENTS = new Set([
  "job_created",
  "job_started",
  "job_complete",
  "job_failed",
  "stage_complete",
]);

/**
 * SSE event_types that warrant refetching a single job snapshot (detail page).
 */
export const JOB_DETAIL_REFETCH_EVENTS = new Set([
  "job_started",
  "job_complete",
  "job_failed",
  "stage_start",
  "stage_complete",
]);
