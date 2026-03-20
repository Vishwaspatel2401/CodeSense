import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { StreamEventPayload } from "@/types";
import { AgentPayloadBody } from "@/components/AgentPayloadBody";
import { EventRow } from "@/components/ui/EventRow";
import { EmptyState } from "@/components/ui/EmptyState";
import { MessageSquare } from "lucide-react";

const STAGE_FILTERS = ["all", "hunter", "coder", "evaluator"] as const;
type StageFilter = (typeof STAGE_FILTERS)[number];

function defaultFollowTail(jobStatus: string | undefined): boolean {
  if (!jobStatus) return true;
  const s = jobStatus.toLowerCase();
  return s !== "completed" && s !== "failed";
}

function filterLinesByStage(
  lines: StreamEventPayload[],
  stage: StageFilter,
): StreamEventPayload[] {
  if (stage === "all") return lines;
  return lines.filter((e) => e.stage.toLowerCase() === stage);
}

/** Drop rows that only existed to surface raw model text (or dossier JSON) in the UI. */
function isHiddenStreamEvent(e: StreamEventPayload): boolean {
  if (e.event_type === "llm_output") return true;
  if (e.event_type === "artifact") {
    const kind =
      typeof e.data?.kind === "string" ? e.data.kind : "";
    return kind === "target_dossier";
  }
  if (e.event_type !== "thinking") return false;
  const d = e.data;
  if (!d || typeof d !== "object") return false;
  const msg = typeof d.message === "string" ? d.message : "";
  const raw =
    typeof d.raw_openrouter_reply === "string" ? d.raw_openrouter_reply : "";
  return Boolean(raw && /openrouter raw reply/i.test(msg));
}

const SCROLL_BOTTOM_PX = 48;

export function ThinkingStream({
  events,
  jobStatus,
}: {
  events: StreamEventPayload[];
  /** Used to default "Follow latest" on for live runs, off when completed/failed. */
  jobStatus?: string;
}) {
  const lines = useMemo(
    () =>
      events.filter(
        (e) =>
          (e.event_type === "thinking" ||
            e.event_type === "output" ||
            e.event_type === "error" ||
            e.event_type === "artifact") &&
          !isHiddenStreamEvent(e),
      ),
    [events],
  );

  const [stageFilter, setStageFilter] = useState<StageFilter>("all");
  const filtered = useMemo(
    () => filterLinesByStage(lines, stageFilter),
    [lines, stageFilter],
  );

  const [expandedHeight, setExpandedHeight] = useState(false);
  const [followTail, setFollowTail] = useState(() =>
    defaultFollowTail(jobStatus),
  );
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setFollowTail(defaultFollowTail(jobStatus));
  }, [jobStatus]);

  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, []);

  const onScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    const atBottom = dist <= SCROLL_BOTTOM_PX;
    if (!atBottom) setFollowTail(false);
  }, []);

  const lastFingerprint = useMemo(() => {
    const last = filtered[filtered.length - 1];
    return last
      ? `${last.timestamp}|${last.stage}|${last.event_type}`
      : "";
  }, [filtered]);

  useLayoutEffect(() => {
    if (!followTail || filtered.length === 0) return;
    scrollToBottom();
  }, [followTail, lastFingerprint, filtered.length, scrollToBottom]);

  const handleJumpToLatest = useCallback(() => {
    setFollowTail(true);
    requestAnimationFrame(() => scrollToBottom());
  }, [scrollToBottom]);

  const maxHeightClass = expandedHeight
    ? "max-h-[85vh]"
    : "max-h-[min(36rem,70vh)]";

  if (lines.length === 0) {
    return (
      <EmptyState
        icon={<MessageSquare className="h-8 w-8 opacity-40" />}
        title="No agent messages yet"
        description="Connect to the live stream or wait for Hunter / Coder / Evaluator output."
        className="border-surface-border/60 py-8"
      />
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
        <div
          className="flex flex-wrap gap-1.5"
          role="group"
          aria-label="Filter by stage"
        >
          {STAGE_FILTERS.map((key) => {
            const label =
              key === "all"
                ? "All"
                : key.charAt(0).toUpperCase() + key.slice(1);
            const active = stageFilter === key;
            return (
              <button
                key={key}
                type="button"
                onClick={() => setStageFilter(key)}
                className={`focus-ring rounded-md border px-2.5 py-1 text-xs font-medium transition-colors ${
                  active
                    ? "border-accent/50 bg-accent/15 text-accent"
                    : "border-surface-border bg-surface-elevated/40 text-slate-400 hover:border-surface-border hover:text-slate-200"
                }`}
              >
                {label}
              </button>
            );
          })}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-500">
            <input
              type="checkbox"
              className="focus-ring rounded border-surface-border bg-surface text-accent"
              checked={followTail}
              onChange={(e) => {
                const on = e.target.checked;
                setFollowTail(on);
                if (on) requestAnimationFrame(() => scrollToBottom());
              }}
            />
            Follow latest
          </label>
          <button
            type="button"
            onClick={handleJumpToLatest}
            className="focus-ring rounded-md border border-surface-border bg-surface-elevated/40 px-2.5 py-1 text-xs font-medium text-slate-300 hover:border-accent/30 hover:text-white"
          >
            Jump to latest
          </button>
          <button
            type="button"
            onClick={() => setExpandedHeight((v) => !v)}
            className="focus-ring rounded-md border border-surface-border bg-surface-elevated/40 px-2.5 py-1 text-xs font-medium text-slate-300 hover:border-accent/30 hover:text-white"
            aria-pressed={expandedHeight}
          >
            {expandedHeight ? "Compact height" : "Expand height"}
          </button>
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="rounded-md border border-surface-border/80 bg-surface-elevated/20 px-4 py-6 text-center text-sm text-slate-400">
          <p>No events for this stage.</p>
          <button
            type="button"
            onClick={() => setStageFilter("all")}
            className="focus-ring mt-2 text-xs font-medium text-accent hover:underline"
          >
            Show all stages
          </button>
        </div>
      ) : (
        <div
          ref={scrollRef}
          onScroll={onScroll}
          className={`${maxHeightClass} overflow-y-auto overflow-x-hidden pr-1`}
          aria-label="Agent thinking and output"
          role="log"
          aria-live="polite"
          aria-relevant="additions"
        >
          <ul className="space-y-3">
            {filtered.map((e, i) => (
              <li key={`${e.timestamp}-${e.stage}-${i}`} className="rounded-md">
                <EventRow event={e} compact />
                <div className="mt-2 border-l-2 border-surface-border pl-3">
                  <AgentPayloadBody event={e} />
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
