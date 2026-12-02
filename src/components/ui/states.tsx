import type { ReactNode } from "react";
import { Inbox } from "lucide-react";
import { cn } from "@/lib/utils";
export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cn("animate-pulse rounded-r6 bg-line", className)} />;
}
/** pen.dev EmptyState: 아이콘·제목·설명·행동 한 개. */
export function EmptyState({ title, desc, action, icon }: { title: ReactNode; desc?: ReactNode; action?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-r10 border border-dashed border-line-strong bg-surface px-6 py-10 text-center">
      <span className="text-ink-3">{icon ?? <Inbox size={24} aria-hidden />}</span>
      <p className="text-16 font-semibold text-ink">{title}</p>
      {desc && <p className="max-w-md text-13 text-ink-3">{desc}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}
