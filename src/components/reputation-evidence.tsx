"use client";
import { useState } from "react";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import { RefreshCw } from "lucide-react";
import { State } from "./live-shared";
import { buttonVariants } from "./ui/button";
import { EmptyState } from "./ui/states";
const states: Record<string, string> = {
  confirmed: "데이터 확인됨",
  insufficient: "정보 부족",
  unverified: "미확인",
  failed: "수집 실패",
  not_applicable: "해당 없음",
  stale: "오래된 자료",
};
const axes: Record<string, string> = {
  security: "보안 운영",
  maintenance: "유지보수",
  provenance: "출처 추적",
  documentation: "문서",
  tests: "테스트",
  popularity: "인기도",
};
const statusColor: Record<string, string> = { confirmed: "#059669", insufficient: "#D97706", failed: "#DC2626", stale: "#EA580C", not_applicable: "#CBD2E1" };
/** 영역별 근거 상태 누적 막대. 총점·퍼센트 헤드라인은 만들지 않는다. 미확인은 빗금으로 남긴다. */
function StatusStack({ metrics, axisNames }: { metrics: { axis: string; status: string }[]; axisNames: Record<string, string> }) {
  const byAxis = new Map<string, Map<string, number>>();
  for (const m of metrics) {
    const a = byAxis.get(m.axis) ?? new Map<string, number>();
    a.set(m.status, (a.get(m.status) ?? 0) + 1);
    byAxis.set(m.axis, a);
  }
  if (!byAxis.size) return null;
  const order = ["confirmed", "insufficient", "stale", "failed", "unverified", "not_applicable"];
  return (
    <section aria-label="영역별 근거 상태" className="rounded-r10 border border-line bg-surface p-4">
      <h3 className="text-16 font-semibold">영역별 근거 상태</h3>
      <p className="mb-3 mt-1 text-13 text-ink-3">항목 수 기준 · 확인된 항목이 많아도 안전을 뜻하지 않습니다</p>
      <ul className="mb-3 flex flex-wrap gap-4 text-13 text-ink-2">
        {order.map((k) => (
          <li key={k} className="flex items-center gap-1.5"><i className={`h-3 w-3 rounded-sm ${k === "unverified" ? "hatch" : ""}`} style={k === "unverified" ? undefined : { background: statusColor[k] }} />{states[k] ?? k}</li>
        ))}
      </ul>
      <ul className="space-y-2">
        {[...byAxis].map(([axis, counts]) => (
          <li key={axis} className="grid grid-cols-[7rem_minmax(0,1fr)] items-center gap-3 text-13">
            <span className="text-ink-2">{axisNames[axis] ?? axis}</span>
            <span className="flex h-3 overflow-hidden rounded-full bg-line" role="img" aria-label={order.filter((k) => counts.get(k)).map((k) => `${states[k] ?? k} ${counts.get(k)}`).join(", ")}>
              {order.map((k) => counts.get(k) ? <span key={k} className={k === "unverified" ? "hatch" : ""} style={{ flex: counts.get(k), background: k === "unverified" ? undefined : statusColor[k] }} /> : null)}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
export function ReputationEvidence({
  owner,
  name,
  version,
  canCollect,
}: {
  owner: string;
  name: string;
  version: string;
  canCollect: boolean;
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [axis, setAxis] = useState(""),
    [status, setStatus] = useState(""),
    [q, setQ] = useState(""),
    [offset, setOffset] = useState(0);
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}/reputation", {
          params: { path: { owner, name }, query: { version, offset } },
          signal,
        }),
      ),
    `${owner}/${name}/${version}/${offset}`,
  );
  const latest = r.data?.entries?.[0];
  async function collect() {
    setBusy(true);
    setError("");
    try {
      await unwrap(
        api.POST("/api/repositories/{owner}/{name}/reputation/collect", {
          params: { path: { owner, name }, query: { version } },
        }),
      );
      setOffset(0);
      r.retry();
    } catch (e) {
      setError(e instanceof Error ? e.message : "수집 실패");
    } finally {
      setBusy(false);
    }
  }
  const entries = r.data?.entries ?? [];
  const shown = (latest?.metrics ?? []).filter((m) => (!axis || m.axis === axis) && (!status || m.status === status) && (!q || `${m.id} ${m.reason ?? ""}`.toLowerCase().includes(q.toLowerCase())));
  const th = "bg-canvas px-4 py-3 text-left font-semibold text-ink-3";
  const field = "h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14";
  return (
    <section aria-label="평판 근거" className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-24 font-bold">평판 근거 상세</h2>
          <p className="mt-1 text-14 text-ink-2">
            지표별 원자료 링크와 평가 이력을 확인합니다. 독립 평가가 완료되지 않아 총점을 제공하지 않습니다.
            평판은 서명 실패나 중대한 보안 위험을 상쇄하지 않습니다.
          </p>
        </div>
        {canCollect && (
          <button
            disabled={busy}
            onClick={collect}
            className="inline-flex h-ctl-md items-center gap-2 rounded-r6 bg-brand px-4 text-14 font-semibold text-white hover:bg-brand-strong disabled:opacity-50"
          >
            <RefreshCw size={16} aria-hidden />
            {busy ? "수집 중…" : "공개 평판 근거 수집"}
          </button>
        )}
      </div>
      {error && <p role="alert" className="rounded-r10 bg-sev-critical-bg px-4 py-3 text-14 text-sev-critical-fg">{error}</p>}
      {!r.data ? (
        <State {...r} />
      ) : !latest ? (
        <EmptyState title="수집된 근거가 없습니다" desc="미확인은 0점이나 안전을 뜻하지 않습니다." />
      ) : (
        <>
          <p className="text-13 text-ink-3">{latest.notice}</p>
          <div role="group" aria-label="평가 영역" className="flex flex-wrap items-center gap-2">
            {[["", "전체 영역"], ...Object.entries(axes)].map(([k, v]) => (
              <button
                key={k}
                type="button"
                aria-pressed={axis === k}
                onClick={() => setAxis(k)}
                className={`inline-flex h-ctl-sm items-center rounded-full border px-3 text-13 ${axis === k ? "border-brand bg-brand-soft font-semibold text-brand-text" : "border-line-strong bg-surface text-ink-2 hover:bg-canvas"}`}
              >
                {v}
              </button>
            ))}
          </div>
          <StatusStack metrics={(latest.metrics ?? []).filter((m) => !axis || m.axis === axis)} axisNames={axes} />
          <div className="rounded-r10 border border-line bg-surface">
            <div className="flex flex-wrap items-center gap-2 p-3">
              <input aria-label="지표 검색" placeholder="지표 id 검색" value={q} onChange={(e) => setQ(e.target.value)} className={`${field} min-w-0 flex-[1_1_12rem]`} />
              <select aria-label="근거 상태" value={status} onChange={(e) => setStatus(e.target.value)} className={field}>
                <option value="">전체</option>
                {Object.entries(states).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <span className="ml-auto text-13 text-ink-3">
                {axis ? axes[axis] : "전체 영역"} · 정책 {latest.policy_version} · 수집 <time dateTime={latest.collected_at}>{new Date(latest.collected_at).toLocaleDateString("ko-KR")}</time>
              </span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-13">
                <thead><tr>{["이름", "타입", "설명"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
                <tbody>
                  {shown.map((m) => (
                    <tr key={m.id} className="border-t border-line align-top">
                      <td className="px-4 py-3 font-mono text-12">{m.id}<span className="block font-sans text-12 text-ink-3">{axes[m.axis]}</span></td>
                      <td className="px-4 py-3">{states[m.status]} · {m.value == null ? "측정값 없음" : String(m.value)}</td>
                      <td className="px-4 py-3 text-ink-2">
                        <span className="block text-12 text-ink-3">{m.formula}</span>
                        {m.reason && <span className="block">{m.reason}</span>}
                        {m.source_url ? (
                          <a className="break-all font-semibold text-brand-text underline" href={m.source_url} target="_blank" rel="noreferrer">
                            공개 원자료 ↗ {m.source_url.replace(/^https?:\/\//, "")}
                          </a>
                        ) : (
                          <span className="block">수집 manifest 근거 또는 외부 출처 없음</span>
                        )}
                      </td>
                    </tr>
                  ))}
                  {!shown.length && <tr><td colSpan={3} className="px-4 py-6 text-center text-ink-3">조건에 맞는 지표가 없습니다.</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
          <EmptyState title="미확인은 0점이나 안전을 뜻하지 않습니다" desc="원자료가 없는 지표는 ‘미확인’으로 두고 숨기지 않습니다. 계산식: 확인된 항목 수 ÷ 해당 없음 제외 항목 수 × 100. false·0도 확인된 원자료이며 좋은 평가를 뜻하지 않습니다. 7일이 지난 자료는 ‘오래된 자료’로 표시됩니다." />
          <div className="rounded-r10 border border-line bg-surface">
            <h3 className="px-4 pt-4 text-16 font-semibold">선택 버전의 평가 이력</h3>
            <p className="px-4 pb-2 text-13 text-ink-3">근거 충족률 변화 · 같은 정책에서만 비교하세요 · 평가 이력 {offset + 1}–{offset + entries.length}{r.data.next_offset != null ? ` · next_offset ${r.data.next_offset}` : ""}</p>
            <div className="overflow-x-auto">
              <table className="w-full text-13">
                <thead>
                  <tr>
                    <th className={th}>시각</th>
                    <th className={th}>정책</th>
                    {Object.entries(axes).filter(([k]) => k !== "popularity").map(([k, v]) => <th key={k} className={th}>{v}</th>)}
                    <th className={th}>직전 대비</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map((e, i) => {
                    const prev = entries[i + 1];
                    const same = prev && prev.policy_version === e.policy_version;
                    const confirmed = (x: typeof e) => (x.metrics ?? []).filter((m) => m.status === "confirmed").length;
                    const delta = same ? confirmed(e) - confirmed(prev) : null;
                    return (
                      <tr key={e.collected_at} className="border-t border-line">
                        <td className="px-4 py-3 font-mono text-12">{e.collected_at}</td>
                        <td className="px-4 py-3">{e.policy_version}</td>
                        {Object.keys(axes).filter((k) => k !== "popularity").map((k) => (
                          <td key={k} className="px-4 py-3 tabular-nums">{e.coverage?.[k] ?? "미확인"}%</td>
                        ))}
                        <td className="px-4 py-3 text-ink-2">{delta == null ? (prev ? "정책이 달라 비교하지 않음" : "첫 평가") : `확인된 지표 ${delta > 0 ? "+" : ""}${delta}`}</td>
                      </tr>
                    );
                  })}
                  {!entries.length && <tr><td colSpan={8} className="px-4 py-6 text-center text-ink-3">이력이 없습니다.</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="flex items-center justify-center gap-3 p-3">
              <button type="button" className={buttonVariants({ variant: "secondary", size: "sm" })} disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 20))}>
                이전 이력
              </button>
              <button type="button" className={buttonVariants({ variant: "secondary", size: "sm" })} disabled={r.data.next_offset == null} onClick={() => setOffset(r.data!.next_offset!)}>
                다음 이력
              </button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
