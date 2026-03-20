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
      className={`flex min-w-[100px] flex-col items-center gap-1 rounded-lg border p-3 transition-[border-color,box-shadow,opacity,transform] duration-layout motion-reduce:transition-none ${
        state === "active"
          ? "border-accent bg-accent/10 shadow-accent-glow ring-1 ring-accent/25 motion-safe:scale-[1.02]"
          : state === "done"
            ? "border-emerald-500/40 bg-emerald-500/5"
            : "border-surface-border bg-surface/50 opacity-70"
      }`}
      data-stage={name}
    >
      {state === "active" ? (
        <Loader2 className="h-5 w-5 animate-spin text-accent motion-reduce:animate-none" />
      ) : state === "done" ? (
        <Check className="w-5 h-5 text-emerald-400" />
      ) : (
        <Circle className="w-5 h-5 text-slate-600" />
      )}
      <span className="text-xs font-medium text-slate-200">{label}</span>
    </div>
  );
}
