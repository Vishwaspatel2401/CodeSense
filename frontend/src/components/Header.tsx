import { Link } from "react-router-dom";
import { Activity } from "lucide-react";

export function Header() {
  return (
    <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center border-b border-surface-border bg-surface-card/80 backdrop-blur-sm">
      <div className="mx-auto flex h-full w-full max-w-6xl items-center gap-3 px-4">
        <Link
          to="/"
          className="group flex items-center gap-2 transition-[transform] duration-layout hover:scale-[1.02] active:scale-[0.98]"
        >
          <div className="relative rounded-lg bg-gradient-to-br from-accent/25 to-glow-violet/20 p-2 text-accent shadow-accent-glow ring-1 ring-accent/30 transition-[box-shadow,ring-color] duration-layout group-hover:ring-accent/50">
            <Activity
              className="h-6 w-6 transition-transform duration-layout group-hover:scale-110"
              aria-hidden
            />
          </div>
          <div>
            <h1 className="bg-gradient-to-r from-white via-slate-100 to-slate-300 bg-clip-text text-xl font-semibold tracking-tight text-transparent transition-opacity duration-layout group-hover:opacity-90">
              CodeSense
            </h1>
            <p className="sr-only">
              PR comment to Hunter, Coder, Evaluator, then draft PR and comment
            </p>
          </div>
        </Link>
      </div>
    </header>
  );
}
