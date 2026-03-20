import { useMemo, useState, type ReactNode } from "react";
import { AgentStage, type AgentName } from "./AgentStage";
import { DockerLogs } from "./DockerLogs";
import { ThinkingStream } from "./ThinkingStream";
import { ResultLinks } from "./ResultLinks";
import type { JobDetail } from "@/types";
import type { StreamEventPayload } from "@/types";
import { ChevronDown, ChevronRight } from "lucide-react";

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

function Section({
  id,
  title,
  description,
  defaultOpen = true,
  children,
}: {
  id: string;
  title: string;
  description?: string;
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section
      className="overflow-hidden rounded-xl border border-surface-border bg-surface-card shadow-panel transition-[box-shadow,border-color] duration-layout hover:border-accent/15"
      aria-labelledby={`${id}-heading`}
    >
      <button
        type="button"
        id={`${id}-heading`}
        onClick={() => setOpen((o) => !o)}
        className="focus-ring flex w-full items-start justify-between gap-3 border-b border-surface-border/80 bg-surface-elevated/30 px-4 py-3 text-left transition-colors duration-layout hover:bg-surface-elevated/50"
        aria-expanded={open}
        aria-controls={`${id}-panel`}
      >
        <div>
          <h2 className="text-sm font-semibold text-white">{title}</h2>
          {description && (
            <p className="mt-0.5 text-xs text-slate-500">{description}</p>
          )}
        </div>
        {open ? (
          <ChevronDown className="mt-0.5 h-4 w-4 shrink-0 text-slate-500 transition-transform duration-layout" />
        ) : (
          <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-slate-500 transition-transform duration-layout" />
        )}
      </button>
      <div id={`${id}-panel`} hidden={!open} className="p-4">
        {open ? children : null}
      </div>
    </section>
  );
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
    <div className="space-y-4">
      <Section
        id="pipeline"
        title="Agent pipeline"
        description="GitHub webhook → Hunter → Coder → Evaluator → reporting"
        defaultOpen
      >
        <div className="flex flex-wrap items-center justify-center gap-2 sm:justify-start">
          <AgentStage name="hunter" label="Hunter" state={pipeline.hunter} />
          <span className="hidden text-slate-600 sm:inline" aria-hidden>
            →
          </span>
          <AgentStage name="coder" label="Coder" state={pipeline.coder} />
          <span className="hidden text-slate-600 sm:inline" aria-hidden>
            →
          </span>
          <AgentStage
            name="evaluator"
            label="Evaluator"
            state={pipeline.evaluator}
          />
        </div>
        {primary && (
          <p className="mt-3 text-xs text-slate-500">
            Hunter primary focus:{" "}
            <code className="text-slate-300">{primary}</code>
          </p>
        )}
      </Section>

      <Section
        id="agent-stream"
        title="Agent stream"
        description="Thinking, tool output, and errors from Hunter / Coder / Evaluator"
        defaultOpen
      >
        <ThinkingStream events={events} jobStatus={job.status} />
      </Section>

      <Section
        id="docker"
        title="Evaluator · Docker"
        description="Sandbox test runs (stdout / stderr)"
        defaultOpen
      >
        <DockerLogs events={events} />
      </Section>

      <Section
        id="github"
        title="GitHub results"
        description="Draft PR, PR comment, and workflow outcome"
        defaultOpen
      >
        <ResultLinks job={job} />
      </Section>
    </div>
  );
}
