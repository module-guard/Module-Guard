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

export type SankeyLink = { from: string; to: string; value: number; kind: "normal" | "source" | "opaque"; col?: 0 | 1 };
const kindColor = { normal: "#DDD8FF", source: "#F7DDC4", opaque: "#CBD2E1" } as const;

/** N열 Sankey(2~3열). 띠 굵기 = 흐름 수. 열 c 의 노드는 col=c 인 링크의 from, col=c-1 인 링크의 to 다.
 * 외부 불투명·해석 불가는 회색 띠와 빗금 노드로 남긴다. 노드 높이는 흐름당 최대 UNIT px. */
export function Sankey({ links, onNode, width = 900 }: { links: SankeyLink[]; onNode?: (name: string, side: "from" | "to") => void; width?: number }) {
  const total = links.filter((l) => (l.col ?? 0) === 0).reduce((a, l) => a + l.value, 0);
  if (!total) return null;
  const cols = Math.max(...links.map((l) => (l.col ?? 0) + 2));
  const NW = 190, GAP = 10, pad = 8, UNIT = 36;
  const place = (c: number) => {
    // 첫 열은 나가는 링크의 합계, 그 뒤 열은 들어오는 링크의 합계가 노드 크기다.
    const m = new Map<string, number>();
    for (const l of links) {
      const lc = l.col ?? 0;
      if (c === 0 ? lc === 0 : lc === c - 1) {
        const key = c === 0 ? l.from : l.to;
        m.set(key, (m.get(key) ?? 0) + l.value);
      }
    }
    const names = [...m.keys()].sort((x, y) => m.get(y)! - m.get(x)!).slice(0, 10);
    const unit = Math.min(UNIT, (360 - pad * 2 - GAP * Math.max(0, names.length - 1)) / total);
    let y = pad;
    return new Map(names.map((n) => { const h = Math.max(24, m.get(n)! * unit); const r = { y, h, v: m.get(n)!, outUsed: 0, inUsed: 0 }; y += h + GAP; return [n, r]; }));
  };
  const columns = Array.from({ length: cols }, (_, c) => place(c));
  const H = Math.max(...columns.flatMap((m) => [...m.values()].map((b) => b.y + b.h))) + pad;
  const xAt = (c: number) => (c * (width - NW)) / (cols - 1);
  const hatch = (n: string) => /불투명|해석 불가/.test(n);
  const node = (name: string, b: { y: number; h: number; v: number }, c: number) => {
    const side = c === cols - 1 ? "to" : "from";
    return (
      <g key={`${c}:${name}`} transform={`translate(${xAt(c)},${b.y})`} role={onNode ? "button" : undefined} tabIndex={onNode ? 0 : undefined} aria-label={`${name} ${b.v}`}
        onClick={() => onNode?.(name, side)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onNode?.(name, side)} className={onNode ? "cursor-pointer outline-none focus-visible:[&>rect]:stroke-navy" : ""}>
        <rect width={NW} height={b.h} rx={6} fill={hatch(name) ? "url(#hatch)" : name.startsWith("data.") ? "#C2410C" : name.startsWith("output") ? "#047857" : c === 1 ? "#5443DB" : "#6D5DFB"} />
        <text x={NW / 2} y={b.h / 2} dy="0.35em" textAnchor="middle" fontSize={12} fontWeight={600} fill={hatch(name) ? "#15234A" : "#fff"}>{`${name.length > 24 ? name.slice(0, 23) + "…" : name} (${b.v})`}</text>
      </g>
    );
  };
  // 각 열은 가장 큰 10개 묶음만 그린다. 그리지 못한 연결은 숨기지 않고 개수를 알린다.
  const dropped = links.filter((l) => { const c = l.col ?? 0; return !columns[c].get(l.from) || !columns[c + 1].get(l.to); }).length;
  return (
    <>
    <svg viewBox={`0 0 ${width} ${H}`} role="img" aria-label={`흐름 Sankey: ${[...columns[0].keys()].join(", ")} → … → ${[...columns[cols - 1].keys()].join(", ")}`} className="h-auto w-full max-w-full">
      <defs>
        <pattern id="hatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="8" height="8" fill="#F8FAFC" /><rect width="4" height="8" fill="#E2E8F0" /></pattern>
      </defs>
      {links.map((l, i) => {
        const c = l.col ?? 0;
        const a = columns[c].get(l.from), b = columns[c + 1].get(l.to);
        if (!a || !b) return null;
        const t = Math.max(2, (l.value / a.v) * a.h);
        const t2 = Math.max(2, (l.value / b.v) * b.h);
        const y1 = a.y + a.outUsed, y2 = b.y + b.inUsed;
        a.outUsed += t; b.inUsed += t2;
        const xa = xAt(c) + NW, xb = xAt(c + 1), mx = (xa + xb) / 2;
        return <path key={i} d={`M${xa},${y1} C${mx},${y1} ${mx},${y2} ${xb},${y2} L${xb},${y2 + t2} C${mx},${y2 + t2} ${mx},${y1 + t} ${xa},${y1 + t} Z`} fill={kindColor[l.kind]} opacity={0.85}><title>{`${l.from} → ${l.to}: ${l.value}`}</title></path>;
      })}
      {columns.flatMap((m, c) => [...m].map(([n, b]) => node(n, b, c)))}
    </svg>
    {dropped > 0 && <p role="status" className="mt-2 text-13 text-ink-3">묶음이 많아 각 열의 상위 10개만 그렸습니다. 그리지 않은 연결 {dropped}개는 "표로 보기"에서 확인할 수 있습니다.</p>}
    </>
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
