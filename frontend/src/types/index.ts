export interface JobSummary {
  request_id: string;
  repo_full_name: string;
  pr_number: number;
  status: string;
  current_stage: string;
  created_at: string;
  updated_at: string;
  final_status: string;
  draft_pr_url: string | null;
  comment_url: string | null;
  workflow_success: boolean | null;
  pr_comment_posted: boolean | null;
}

export interface JobsListResponse {
  total: number;
  skip: number;
  limit: number;
  jobs: JobSummary[];
}

export interface StreamEventPayload {
  job_id: string;
  stage: string;
  event_type: string;
  data: Record<string, unknown>;
  timestamp: string;
}

export interface JobDetail extends JobSummary {
  error_message?: string | null;
  workflow_state?: Record<string, unknown>;
}
