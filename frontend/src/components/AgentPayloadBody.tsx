import type { StreamEventPayload } from "@/types";

function diffLineClass(line: string): string {
  if (line.startsWith("diff --git"))
    return "bg-slate-800/60 text-slate-100 font-medium";
  if (line.startsWith("+++") || line.startsWith("---")) return "text-slate-500";
  if (line.startsWith("@@")) return "bg-amber-500/10 text-amber-200/90";
  if (line.startsWith("+")) return "bg-emerald-500/15 text-emerald-200";
  if (line.startsWith("-")) return "bg-red-500/15 text-red-200/95";
  return "text-slate-400";
}

export function UnifiedDiffView({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  return (
    <div
      className="overflow-x-auto rounded-md border border-surface-border bg-surface-elevated/50"
      aria-label="Unified diff"
    >
      {lines.map((line, i) => (
        <div
          key={i}
          className={`whitespace-pre px-2 py-px font-mono text-xs leading-relaxed ${diffLineClass(line)}`}
        >
          <span className="inline-block min-h-[1em] w-full">{line || " "}</span>
        </div>
      ))}
    </div>
  );
}

function JsonBlock({ value }: { value: unknown }) {
  let s: string;
  try {
    s = JSON.stringify(value, null, 2);
  } catch {
    s = String(value);
  }
  return (
    <pre className="max-h-[min(24rem,50vh)] overflow-auto whitespace-pre-wrap break-words rounded-md border border-surface-border bg-surface-elevated/30 p-3 font-mono text-xs leading-relaxed text-slate-400 [overflow-wrap:anywhere]">
      {s}
    </pre>
  );
}

function LlmRawBlock({ title, content }: { title: string; content: string }) {
  return (
    <div className="space-y-1">
      <p className="text-[11px] font-medium uppercase tracking-wide text-accent/80">
        {title}
      </p>
      <pre className="max-h-[min(28rem,55vh)] overflow-auto whitespace-pre-wrap break-words rounded-md border border-accent/20 bg-accent/5 p-3 font-mono text-xs leading-relaxed text-slate-300 [overflow-wrap:anywhere]">
        {content}
      </pre>
    </div>
  );
}

function LlmOutputLegacy({ data }: { data: Record<string, unknown> }) {
  const label =
    typeof data.label === "string" ? data.label : "OpenRouter / LLM output";
  const text = typeof data.text === "string" ? data.text : "";
  const agent = typeof data.agent === "string" ? data.agent : "";
  return (
    <div className="space-y-2">
      {(agent || label) && (
        <p className="text-[11px] text-slate-500">
          {[agent && `Agent: ${agent}`, label].filter(Boolean).join(" · ")}
        </p>
      )}
      {text ? (
        <LlmRawBlock title="LLM output" content={text} />
      ) : (
        <p className="text-xs text-slate-500">(empty)</p>
      )}
    </div>
  );
}

const META_KEYS = ["attempt", "evaluator_retry"] as const;

function StructuredThinking({
  data,
}: {
  data: Record<string, unknown>;
}) {
  const msg = typeof data.message === "string" ? data.message : null;
  const raw =
    typeof data.raw_openrouter_reply === "string"
      ? data.raw_openrouter_reply
      : null;
  const failSummary =
    typeof data.openrouter_failure_summary === "string"
      ? data.openrouter_failure_summary
      : null;

  const consumed = new Set<string>([
    "message",
    "raw_openrouter_reply",
    "openrouter_failure_summary",
    ...META_KEYS,
  ]);

  const rest: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(data)) {
    if (!consumed.has(k)) rest[k] = v;
  }
  const hasRest = Object.keys(rest).length > 0;

  if (!msg && !raw && !failSummary && !hasRest) {
    return <JsonBlock value={data} />;
  }

  if (
    msg &&
    raw &&
    /openrouter raw reply/i.test(msg) &&
    !failSummary &&
    !hasRest
  ) {
    return null;
  }

  return (
    <div className="space-y-3">
      {msg && <p className="text-slate-300">{msg}</p>}
      {(typeof data.attempt === "number" || data.evaluator_retry === true) && (
        <p className="text-[11px] text-slate-500">
          {typeof data.attempt === "number" && <>Attempt {data.attempt}</>}
          {data.evaluator_retry === true && (
            <>
              {typeof data.attempt === "number" ? " · " : ""}
              retry
            </>
          )}
        </p>
      )}
      {failSummary && (
        <LlmRawBlock title="Evaluator LLM summary" content={failSummary} />
      )}
      {hasRest && <JsonBlock value={rest} />}
    </div>
  );
}

function PatchPayload({
  data,
  patch,
}: {
  data: Record<string, unknown>;
  patch: string;
}) {
  const msg = typeof data.message === "string" ? data.message : null;
  const { patch_content: _p, message: _m, ...meta } = data;
  const metaKeys = Object.keys(meta);
  return (
    <div className="space-y-2">
      {msg && <p className="text-slate-300">{msg}</p>}
      <p className="text-[11px] font-medium uppercase tracking-wide text-slate-500">
        Unified diff (+ / −)
      </p>
      <UnifiedDiffView text={patch} />
      {metaKeys.length > 0 && (
        <>
          <p className="text-[11px] text-slate-500">Metadata</p>
          <JsonBlock value={meta} />
        </>
      )}
    </div>
  );
}

/** Rich render: patches, structured thinking (raw LLM text omitted). */
export function AgentPayloadBody({ event }: { event: StreamEventPayload }) {
  const { event_type, data } = event;

  if (event_type === "llm_output") {
    return <LlmOutputLegacy data={data} />;
  }

  if (event_type === "artifact") {
    const kind = typeof data.kind === "string" ? data.kind : "artifact";
    if (kind === "target_dossier") {
      return (
        <div className="space-y-2">
          <p className="text-[11px] text-slate-500">Target dossier (artifact)</p>
          <JsonBlock value={data.dossier ?? data} />
        </div>
      );
    }
    return <JsonBlock value={data} />;
  }

  const patch =
    typeof data.patch_content === "string" && data.patch_content.length > 0
      ? data.patch_content
      : null;
  if (patch) {
    return <PatchPayload data={data} patch={patch} />;
  }

  if (data.dossier != null && typeof data.dossier === "object") {
    const dossierLabel =
      typeof data.message === "string" ? data.message : "Target dossier";
    return (
      <div className="space-y-2">
        <p className="text-slate-300">{dossierLabel}</p>
        <p className="text-[11px] font-medium uppercase tracking-wide text-slate-500">
          Dossier JSON
        </p>
        <JsonBlock value={data.dossier} />
      </div>
    );
  }

  if (typeof data.message === "string" && Object.keys(data).length === 1) {
    return <p className="text-slate-300">{data.message}</p>;
  }

  return <StructuredThinking data={data} />;
}
