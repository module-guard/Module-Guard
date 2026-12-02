"use client";
import { Cell, Pie, PieChart, Tooltip } from "recharts";
import { cn } from "@/lib/utils";

export const sevColors = {
  critical: "#DC2626",
  high: "#EA580C",
  medium: "#D97706",
  low: "#2563EB",
  info: "#64748B",
  unknown: "#CBD2E1",
} as const;
export const sevLabels: Record<keyof typeof sevColors, string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
  info: "Info",
  unknown: "미분류",
};
const order = ["critical", "high", "medium", "low", "info", "unknown"] as const;
export type Counts = Record<(typeof order)[number], number>;

/** pen.dev Donut: 가운데에 값과 라벨. 모두 0이면 빈 고리만 그린다. */
export function Donut({ data, value, label, size = 160, thickness = 20 }: { data: { key: string; value: number; color: string; name?: string }[]; value: string | number; label: string; size?: number; thickness?: number }) {
  const sum = data.reduce((a, d) => a + d.value, 0);
  const shown = sum ? data.filter((d) => d.value > 0) : [{ key: "empty", value: 1, color: "#E7E9F2" }];
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }} role="img" aria-label={`${label} ${value}`}>
      <PieChart width={size} height={size}>
        <Tooltip formatter={(v: number, _n: string, item: { payload?: { name?: string; key?: string } }) => [v, item.payload?.name ?? item.payload?.key ?? ""]} separator=": " wrapperStyle={{ zIndex: 20 }} />
        <Pie data={shown} nameKey="name" dataKey="value" innerRadius={size / 2 - thickness} outerRadius={size / 2} startAngle={90} endAngle={-270} stroke="none" isAnimationActive={false}>
          {shown.map((d) => <Cell key={d.key} fill={d.color} />)}
        </Pie>
      </PieChart>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-24 font-bold leading-none text-ink tabular-nums">{value}</span>
        <span className="mt-1 text-13 text-ink-3">{label}</span>
      </div>
    </div>
  );
}

/** 심각도 도넛과 범례. 미분류는 색뿐 아니라 이름으로도 구분한다. */
export function SeverityDonut({ counts, total }: { counts: Counts; total: number }) {
  return (
    <div className="flex flex-wrap items-center gap-6">
      <Donut data={order.map((k) => ({ key: k, name: sevLabels[k], value: counts[k], color: sevColors[k] }))} value={total} label="탐지" />
      <ul className="space-y-1.5 text-13">
        {order.map((k) => (
          <li key={k} className="flex items-center gap-2">
            <span className="h-3 w-3 rounded-sm" style={{ background: sevColors[k] }} aria-hidden />
            <span className="w-14 text-ink-2">{sevLabels[k]}</span>
            <strong className="tabular-nums text-ink">{counts[k]}</strong>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** pen.dev SeverityStackBar: 길이는 max 대비 비율. 미분류는 빗금. */
export function SeverityStackBar({ counts, max, className }: { counts: Counts; max?: number; className?: string }) {
  const total = order.reduce((a, k) => a + counts[k], 0);
  const scale = max && max > 0 ? Math.min(1, total / max) : 1;
  const text = order.filter((k) => counts[k]).map((k) => `${sevLabels[k]} ${counts[k]}`).join(", ") || "탐지 없음";
  return (
    <div role="img" aria-label={text} className={cn("h-3 overflow-hidden rounded-full bg-line", className)}>
      <div className="flex h-full" style={{ width: `${total ? scale * 100 : 0}%` }}>
        {order.map((k) => counts[k] > 0 && (
          <span key={k} className={k === "unknown" ? "hatch" : ""} style={{ flex: counts[k], background: k === "unknown" ? undefined : sevColors[k] }} />
        ))}
      </div>
    </div>
  );
}
