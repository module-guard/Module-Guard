import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
/** pen.dev Card: 흰 바탕, line 테두리, 모서리 10, 안쪽 16. */
export function Card({ title, desc, action, children, className }: { title?: ReactNode; desc?: ReactNode; action?: ReactNode; children?: ReactNode; className?: string }) {
  return (
    <section className={cn("min-w-0 rounded-r10 border border-line bg-surface p-4", className)}>
      {(title || action) && (
        <header className="mb-3 flex items-start justify-between gap-3">
          <div className="min-w-0">
            {title && <h2 className="text-16 font-semibold text-ink">{title}</h2>}
            {desc && <p className="mt-1 text-13 text-ink-3">{desc}</p>}
          </div>
          {action}
        </header>
      )}
      {children}
    </section>
  );
}
/** pen.dev StatTile: 지표 이름·큰 숫자·보조 설명. */
export function StatTile({ label, value, sub, icon, className }: { label: ReactNode; value: ReactNode; sub?: ReactNode; icon?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-1 rounded-r10 border border-line bg-surface p-4", className)}>
      <div className="flex items-center gap-2 text-13 text-ink-3">{icon}{label}</div>
      <div className="text-32 font-bold leading-tight text-ink tabular-nums">{value}</div>
      {sub && <div className="text-13 text-ink-3">{sub}</div>}
    </div>
  );
}
