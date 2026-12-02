"use client";
import { cn } from "@/lib/utils";
/** pen.dev SegmentedControl: 같은 층위의 보기 전환. */
export function Segmented<T extends string>({ value, onChange, options, label }: { value: T; onChange: (v: T) => void; options: { value: T; label: string }[]; label: string }) {
  return (
    <div role="group" aria-label={label} className="inline-flex gap-1 rounded-r6 bg-line p-1">
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)} className={cn("h-ctl-sm whitespace-nowrap rounded-r6 px-3 text-13", o.value === value ? "bg-surface font-semibold text-brand-text shadow-sm" : "text-ink-2 hover:text-navy")}>
          {o.label}
        </button>
      ))}
    </div>
  );
}
