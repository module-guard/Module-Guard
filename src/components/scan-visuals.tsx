"use client";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** 칸 색은 건수 구간(0 / 1 / 2–3 / 4+)으로 나눈다. 숫자도 함께 적는다. */
const heat = (n: number) => (n === 0 ? "bg-canvas text-ink-3" : n === 1 ? "bg-brand-soft text-brand-text" : n < 4 ? "bg-[#C4B8FD] text-navy" : "bg-brand text-white");
export function Heatmap({ rows, cols, cell, onCell, rowLabel = "규칙", colLabel = "파일" }: { rows: string[]; cols: string[]; cell: (r: string, c: string) => number; onCell?: (r: string, c: string) => void; rowLabel?: string; colLabel?: string }) {
  return (
    <div className="overflow-x-auto">
      <ul className="mb-3 flex flex-wrap gap-3 text-13 text-ink-2" aria-label="범례">
        {[["0", 0], ["1", 1], ["2–3", 2], ["4+", 4]].map(([l, n]) => (
          <li key={l} className="flex items-center gap-1.5"><i className={cn("h-3.5 w-3.5 rounded-sm border border-line", heat(n as number).split(" ")[0])} />{l}</li>
        ))}
      </ul>
      <table className="border-separate border-spacing-1 text-13" aria-label={`${rowLabel} × ${colLabel} 히트맵`}>
        <thead>
          <tr>
            <th className="sr-only">{rowLabel}</th>
            {cols.map((c) => <th key={c} scope="col" className="max-w-24 truncate px-1 font-normal text-ink-3" title={c}>{c}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r}>
              <th scope="row" className="whitespace-nowrap pr-3 text-left font-mono text-12 font-normal text-ink" title={r}>{r}</th>
              {cols.map((c) => {
                const n = cell(r, c);
                return (
                  <td key={c} className="p-0">
                    <button type="button" disabled={!n || !onCell} onClick={() => onCell?.(r, c)} aria-label={`${r} ${c} ${n}건`}
                      className={cn("flex h-9 w-16 items-center justify-center rounded-r6 tabular-nums enabled:hover:ring-2 enabled:hover:ring-brand", heat(n))}>
                      {n}
                    </button>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export type SankeyLink = { from: string; to: string; value: number; kind: "normal" | "source" | "opaque" };
const kindColor = { normal: "#DDD8FF", source: "#F7DDC4", opaque: "#CBD2E1" } as const;

/** 두 열 Sankey: 띠 굵기 = 흐름 수. 외부 불투명·해석 불가는 회색 띠와 빗금 노드로 남긴다. */
export function Sankey({ links, onNode, width = 900 }: { links: SankeyLink[]; onNode?: (name: string, side: "from" | "to") => void; width?: number }) {
  const total = links.reduce((a, l) => a + l.value, 0);
  if (!total) return null;
  const NW = 200, GAP = 10, pad = 8, UNIT = 36;
  const side = (key: "from" | "to") => {
    const m = new Map<string, number>();
    for (const l of links) m.set(l[key], (m.get(l[key]) ?? 0) + l.value);
    const names = [...m.keys()].sort((a, b) => m.get(b)! - m.get(a)!).slice(0, 10);
    // 노드 높이는 흐름 수에 비례하되 한 흐름당 UNIT(px)을 넘지 않게 한다. 흐름이 적을 때 노드가 화면을 덮지 않게.
    const unit = Math.min(UNIT, (360 - pad * 2 - GAP * (names.length - 1)) / total);
    let y = pad;
    return new Map(names.map((n) => { const h = Math.max(24, m.get(n)! * unit); const r = { y, h, v: m.get(n)!, used: 0 }; y += h + GAP; return [n, r]; }));
  };
  const L = side("from"), R = side("to");
  const H = Math.max(...[...L.values(), ...R.values()].map((b) => b.y + b.h)) + pad;
  const x2 = width - NW;
  const hatch = (n: string) => /불투명|해석 불가/.test(n);
  const node = (name: string, b: { y: number; h: number; v: number }, x: number, s: "from" | "to") => (
    <g key={s + name} transform={`translate(${x},${b.y})`} role={onNode ? "button" : undefined} tabIndex={onNode ? 0 : undefined} aria-label={`${name} ${b.v}`}
      onClick={() => onNode?.(name, s)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onNode?.(name, s)} className={onNode ? "cursor-pointer outline-none focus-visible:[&>rect]:stroke-navy" : ""}>
      <rect width={NW} height={b.h} rx={6} fill={hatch(name) ? "url(#hatch)" : name.startsWith("data.") ? "#C2410C" : name.startsWith("output") ? "#047857" : "#6D5DFB"} />
      <text x={NW / 2} y={b.h / 2} dy="0.35em" textAnchor="middle" fontSize={12} fontWeight={600} fill={hatch(name) ? "#15234A" : "#fff"}>{`${name.length > 24 ? name.slice(0, 23) + "…" : name} (${b.v})`}</text>
    </g>
  );
  return (
    <svg viewBox={`0 0 ${width} ${H}`} role="img" aria-label={`흐름 Sankey: ${[...L.keys()].join(", ")} → ${[...R.keys()].join(", ")}`} className="h-auto w-full max-w-full">
      <defs>
        <pattern id="hatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="8" height="8" fill="#F8FAFC" /><rect width="4" height="8" fill="#E2E8F0" /></pattern>
      </defs>
      {links.map((l, i) => {
        const a = L.get(l.from), b = R.get(l.to);
        if (!a || !b) return null;
        const t = Math.max(2, (l.value / a.v) * a.h);
        const t2 = Math.max(2, (l.value / b.v) * b.h);
        const y1 = a.y + a.used, y2 = b.y + b.used;
        a.used += t; b.used += t2;
        const xa = NW, xb = x2, mx = (xa + xb) / 2;
        return <path key={i} d={`M${xa},${y1} C${mx},${y1} ${mx},${y2} ${xb},${y2} L${xb},${y2 + t2} C${mx},${y2 + t2} ${mx},${y1 + t} ${xa},${y1 + t} Z`} fill={kindColor[l.kind]} opacity={0.85}><title>{`${l.from} → ${l.to}: ${l.value}`}</title></path>;
      })}
      {[...L].map(([n, b]) => node(n, b, 0, "from"))}
      {[...R].map(([n, b]) => node(n, b, x2, "to"))}
    </svg>
  );
}

export function ChartLegend({ items }: { items: { label: string; color: string; hatch?: boolean }[] }) {
  return (
    <ul className="flex flex-wrap gap-4 text-13 text-ink-2">
      {items.map((i) => <li key={i.label} className="flex items-center gap-1.5"><i className={cn("h-3 w-3 rounded-sm", i.hatch && "hatch")} style={i.hatch ? undefined : { background: i.color }} />{i.label}</li>)}
    </ul>
  );
}

export function Notice({ tone = "info", title, children }: { tone?: "info" | "warning"; title: ReactNode; children?: ReactNode }) {
  return (
    <div role="note" className={cn("rounded-r10 px-4 py-3 text-13", tone === "info" ? "bg-sev-low-bg text-sev-low-fg" : "bg-sev-medium-bg text-sev-medium-fg")}>
      <p className="text-14 font-semibold">{title}</p>
      {children && <p className="mt-1">{children}</p>}
    </div>
  );
}
