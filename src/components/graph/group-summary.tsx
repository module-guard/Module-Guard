"use client";
import { useState } from "react";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import type { components } from "@/api/generated/schema";
import { cn } from "@/lib/utils";

type Group = components["schemas"]["GraphGroup"];
const PAGE = 20;

/**
 * 의존성 그래프의 종류별 묶음(서버 집계). 묶음을 누르면 그 종류의 선언을 20개씩 보고, 하나를 골라 중심으로 삼는다.
 * 서버가 이 집계를 주지 않으면(아직 배포되지 않은 서버 등) 아무것도 그리지 않고 그래프는 그대로 동작한다.
 */
export function GroupSummary({ id, onCenter }: { id: string; onCenter: (address: string) => void }) {
  const [open, setOpen] = useState("");
  const r = useApi(
    (signal) =>
      unwrap(api.GET("/api/scans/{scan_id}/graph/groups", { signal, params: { path: { scan_id: id }, query: { limit: 12 } } })),
    `graph-groups:${id}`,
  );
  if (!r.data) return r.error ? null : <p className="my-3 text-13 text-ink-3">종류별 묶음을 세는 중…</p>;
  const d = r.data;
  const group = d.groups.find((g) => g.key === open);
  return (
    <section aria-label="그래프 묶음 요약" className="my-3 rounded-r10 border border-line bg-surface p-4">
      <h3 className="text-16 font-semibold">
        노드 {d.total_nodes.toLocaleString("ko-KR")}개 · 연결 {d.total_edges.toLocaleString("ko-KR")}개를 종류별로 묶어 보여 줍니다
      </h3>
      <p className="mt-1 text-13 text-ink-3">
        서버가 전체 그래프에서 센 값입니다(데이터 흐름 연결 제외)
        {d.unresolved_edges > 0 ? ` · 대상이 선언되지 않은 연결 ${d.unresolved_edges}개` : ""}
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        {d.groups.map((g) => (
          <button
            key={g.key}
            type="button"
            aria-expanded={open === g.key}
            title={`나가는 연결 ${g.outgoing_edges}개 · 들어오는 연결 ${g.incoming_edges}개`}
            onClick={() => setOpen(open === g.key ? "" : g.key)}
            className={cn(
              "inline-flex h-ctl-md items-center gap-1 rounded-r10 border px-3 font-mono text-13",
              open === g.key ? "border-brand bg-brand-soft font-semibold text-brand-text" : "border-line-strong bg-surface text-ink-2 hover:border-brand",
            )}
          >
            {g.label} <span className="tabular-nums">({g.node_count})</span>
          </button>
        ))}
      </div>
      {d.omitted_groups > 0 && (
        <p className="mt-2 text-13 text-ink-3">
          그 밖의 {d.omitted_groups}개 묶음(노드 {d.omitted_nodes}개)은 접어 두었습니다.
        </p>
      )}
      {group && <Members key={group.key} id={id} group={group} onCenter={onCenter} />}
    </section>
  );
}

function Members({ id, group, onCenter }: { id: string; group: Group; onCenter: (address: string) => void }) {
  const [offset, setOffset] = useState(0);
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/scans/{scan_id}/entities", {
          signal,
          params: {
            path: { scan_id: id },
            query: {
              limit: PAGE,
              offset,
              entity_type: group.entity_type as components["schemas"]["EntityType"],
              resource_type: group.resource_type ?? undefined,
            },
          },
        }),
      ),
    `group-members:${id}:${group.key}:${offset}`,
  );
  const rows = r.data ?? [];
  const to = offset + rows.length;
  return (
    <div className="mt-3 rounded-r10 border border-line bg-canvas p-3" role="group" aria-label={`${group.label} 선언 목록`}>
      <p className="text-13 text-ink-2">
        {group.label} · 선언 {group.node_count}개 · 나가는 연결 {group.outgoing_edges} · 들어오는 연결 {group.incoming_edges}
      </p>
      {!r.data ? (
        <p className="mt-2 text-13 text-ink-3">{r.error ? "목록을 불러오지 못했습니다." : "불러오는 중…"}</p>
      ) : (
        <div className="mt-2 grid gap-1">
          {rows.map((e) => (
            <div key={e.id} className="flex items-center justify-between gap-3 text-13">
              <code className="min-w-0 break-all">{e.address}</code>
              <button type="button" className="shrink-0 rounded-r6 border border-line-strong bg-surface px-2 py-1 text-12 font-semibold text-brand-text hover:border-brand" onClick={() => onCenter(e.address)}>
                이 노드 중심으로 보기
              </button>
            </div>
          ))}
        </div>
      )}
      {(offset > 0 || rows.length === PAGE) && (
        <div className="mt-2 flex items-center gap-2 text-12 text-ink-3">
          <button type="button" disabled={!offset} className="rounded-r6 border border-line-strong bg-surface px-2 py-1 disabled:opacity-40" onClick={() => setOffset(Math.max(0, offset - PAGE))}>이전</button>
          <span className="tabular-nums">{rows.length ? offset + 1 : 0}–{to}</span>
          <button type="button" disabled={rows.length < PAGE} className="rounded-r6 border border-line-strong bg-surface px-2 py-1 disabled:opacity-40" onClick={() => setOffset(offset + PAGE)}>다음</button>
        </div>
      )}
    </div>
  );
}
