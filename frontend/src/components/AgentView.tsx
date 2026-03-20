import { useMemo } from "react";
import { AgentStage, type AgentName } from "./AgentStage";
import { DockerLogs } from "./DockerLogs";
import { ThinkingStream } from "./ThinkingStream";
import { ResultLinks } from "./ResultLinks";
import type { JobDetail } from "@/types";
import type { StreamEventPayload } from "@/types";

function derivePipeline(
  job: JobDetail,
  events: StreamEventPayload[],
): Record<AgentName, "pending" | "active" | "done"> {
  const stage = (job.current_stage || "").toLowerCase();
  const status = job.status;

  const hasComplete = (s: string) =>
    events.some((e) => e.stage === s && e.event_type === "stage_complete");

  const hunterDone =
    hasComplete("hunter") ||
    ["coder", "evaluator", "reporter", "done"].includes(stage) ||
    status === "completed" ||
    status === "failed";
  const coderDone =
    hasComplete("coder") ||
    ["evaluator", "reporter", "done"].includes(stage) ||
    status === "completed" ||
    status === "failed";
  const evaluatorDone =
    hasComplete("evaluator") ||
    ["reporter", "done"].includes(stage) ||
    status === "completed" ||
    status === "failed";

  if (status === "queued" || stage === "queued") {
    return { hunter: "pending", coder: "pending", evaluator: "pending" };
  }

  const hunter: "pending" | "active" | "done" = hunterDone
    ? "done"
    : stage === "hunter" || stage === "starting"
      ? "active"
      : "pending";

  const coder: "pending" | "active" | "done" = !hunterDone
    ? "pending"
    : coderDone
      ? "done"
      : stage === "coder"
        ? "active"
        : "pending";

  const evaluator: "pending" | "active" | "done" = !coderDone
    ? "pending"
    : evaluatorDone
      ? "done"
      : stage === "evaluator"
        ? "active"
        : "pending";

  return { hunter, coder, evaluator };
}

export function AgentView({
  job,
  events,
}: {
  job: JobDetail;
  events: StreamEventPayload[];
}) {
  const pipeline = useMemo(() => derivePipeline(job, events), [job, events]);

  const dossier = job.workflow_state?.target_dossier as
    | Record<string, unknown>
    | undefined;
  const primary =
    dossier && typeof dossier === "object" && dossier.primary_file
      ? (dossier.primary_file as { filepath?: string })?.filepath
      : null;

  return (
    <div className="space-y-8">
      <div>
        <h2 className="text-sm font-medium text-slate-400 mb-3">
          Pipeline (GitHub webhook → agents → draft PR + comment)
        </h2>
        <div className="flex flex-wrap items-center gap-2 justify-center sm:justify-start">
          <AgentStage name="hunter" label="Hunter" state={pipeline.hunter} />
          <span className="text-slate-600 hidden sm:inline">→</span>
          <AgentStage name="coder" label="Coder" state={pipeline.coder} />
          <span className="text-slate-600 hidden sm:inline">→</span>
          <AgentStage
            name="evaluator"
            label="Evaluator"
            state={pipeline.evaluator}
          />
        </div>
        {primary && (
          <p className="text-xs text-slate-500 mt-2">
            Hunter primary focus:{" "}
            <code className="text-slate-400">{primary}</code>
          </p>
        )}
      </div>

      <section>
        <h3 className="text-sm font-semibold text-slate-300 mb-2">
          Agent stream (thinking / output)
        </h3>
        <ThinkingStream events={events} />
      </section>

      <section>
        <h3 className="text-sm font-semibold text-slate-300 mb-2">
          Evaluator · Docker test output
        </h3>
        <DockerLogs events={events} />
      </section>

      <section>
        <h3 className="text-sm font-semibold text-slate-300 mb-2">
          GitHub results
        </h3>
        <ResultLinks job={job} />
      </section>
    </div>
  );
}
