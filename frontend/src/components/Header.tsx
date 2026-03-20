import { Link } from "react-router-dom";
import { Activity } from "lucide-react";

export function Header() {
  return (
    <header className="border-b border-surface-border bg-surface-card/80 backdrop-blur-sm sticky top-0 z-10">
      <div className="max-w-6xl mx-auto px-4 py-4 flex items-center gap-3">
        <Link to="/" className="flex items-center gap-2 group">
          <div className="p-2 rounded-lg bg-accent/20 text-accent">
            <Activity className="w-6 h-6" aria-hidden />
          </div>
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-white group-hover:text-accent transition-colors">
              CodeSense
            </h1>
            <p className="text-xs text-slate-400 hidden sm:block">
              PR comment → Hunter → Coder → Evaluator → draft PR & comment
            </p>
          </div>
        </Link>
      </div>
    </header>
  );
}
