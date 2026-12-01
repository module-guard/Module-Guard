"use client";
import { ChevronDown } from "lucide-react";
import type { ReactNode } from "react";
/** pen.dev 접힘 섹션: 아이콘·제목·"펼치기". 열린 때만 자식을 그린다(onToggle 로 지연 로딩 가능). */
export function Accordion({ icon, title, children, onToggle, defaultOpen = false }: { icon?: ReactNode; title: ReactNode; children: ReactNode; onToggle?: (open: boolean) => void; defaultOpen?: boolean }) {
  return (
    <details open={defaultOpen} onToggle={(e) => onToggle?.(e.currentTarget.open)} className="group rounded-r10 border border-line bg-surface">
      <summary className="flex cursor-pointer list-none items-center gap-3 px-4 py-3 text-14 font-semibold text-ink [&::-webkit-details-marker]:hidden">
        {icon && <span className="text-ink-3">{icon}</span>}
        <span className="flex-1">{title}</span>
        <span className="flex items-center gap-1 text-13 font-normal text-ink-3">
          <span className="group-open:hidden">펼치기</span>
          <span className="hidden group-open:inline">접기</span>
          <ChevronDown size={16} aria-hidden className="transition group-open:rotate-180" />
        </span>
      </summary>
      <div className="border-t border-line px-4 pb-4">{children}</div>
    </details>
  );
}
