import { Check, Circle, Loader2 } from "lucide-react";

export type AgentName = "hunter" | "coder" | "evaluator";

export function AgentStage({
  name,
  label,
  state,
}: {
  name: AgentName;
  label: string;
  state: "pending" | "active" | "done";
}) {
  return (
    <div
      className={`flex flex-col items-center gap-1 p-3 rounded-lg border min-w-[100px] ${
        state === "active"
          ? "border-accent bg-accent/10"
          : state === "done"
            ? "border-emerald-500/40 bg-emerald-500/5"
            : "border-surface-border bg-surface/50 opacity-70"
      }`}
      data-stage={name}
    >
      {state === "active" ? (
        <Loader2 className="w-5 h-5 text-accent animate-spin" />
      ) : state === "done" ? (
        <Check className="w-5 h-5 text-emerald-400" />
      ) : (
        <Circle className="w-5 h-5 text-slate-600" />
      )}
      <span className="text-xs font-medium text-slate-200">{label}</span>
    </div>
  );
}
