"use client";
import { useMemo, useState } from "react";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import type { components } from "@/api/generated/schema";
import { GraphCanvas } from "./graph/graph-canvas";
import { FlaskConical, TriangleAlert } from "lucide-react";
import { State } from "./live-shared";
type Status = components["schemas"]["DynamicRun"]["status"];
const words: Record<Status, string> = {
  success: "성공",
  failed: "실패",
  aborted: "중단",
  timeout: "시간 초과",
  not_run: "미실행",
  unobservable: "관측 불가",
};
export function DynamicDemo() {
  const [scenario, setScenario] = useState<Status>("success"),
    [filter, setFilter] = useState(""),
    [selected, setSelected] = useState("");
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/dynamic-demo/{scenario}", {
          params: { path: { scenario } },
          signal,
        }),
      ),
    scenario,
  );
  const run = r.data,
    stages = (run?.stages ?? []).filter((s) => !filter || s.status === filter);
  const graphNodes = useMemo(
    () =>
      run?.nodes?.map((n) => ({
        id: n.id,
        address: n.id,
        type: n.resource_type,
      })),
    [run],
  );
  const graphEdges = useMemo(
    () => run?.edges?.map((e) => ({ ...e, type: "합성 연결" })),
    [run],
  );
  const field = "h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14";
  const statusTone: Record<string, string> = {
    success: "bg-ok-bg text-ok-fg",
    failed: "bg-sev-critical-bg text-sev-critical-fg",
    aborted: "bg-sev-high-bg text-sev-high-fg",
    timeout: "bg-sev-high-bg text-sev-high-fg",
    not_run: "bg-sev-info-bg text-sev-info-fg",
    unobservable: "hatch",
  };
  return (
    <section
      aria-label="동적 분석 비실행 데모"
      className="my-5 space-y-4 rounded-r10 border border-line bg-surface p-4"
    >
      <div>
        <h2 className="text-20 font-semibold">동적 분석 · 비실행 데모</h2>
        <p className="mt-1 text-13 text-ink-3">Terraform 코드를 실행하지 않았습니다. 합성 fixture와 가상 시각입니다.</p>
      </div>
      <ul aria-label="시나리오 상태 범례" className="flex flex-wrap gap-2 text-12 font-semibold">
        <li className="inline-flex h-6 items-center gap-1 rounded-full bg-brand-soft px-2 text-brand-text"><FlaskConical size={12} aria-hidden />비실행 데모</li>
        {Object.entries(words).map(([k, v]) => <li key={k} className={`inline-flex h-6 items-center rounded-full px-2 ${statusTone[k]}`}>{v}</li>)}
      </ul>
      <p role="status" className="flex items-start gap-3 rounded-r10 bg-sev-medium-bg px-4 py-3 text-sev-medium-fg">
        <TriangleAlert size={20} aria-hidden className="mt-0.5 shrink-0" />
        <span>
          <strong className="block text-14">실제 worker 미연결 — 이 모듈·검사의 실행 결과가 아닙니다</strong>
          <span className="text-13">
            실제 worker 미연결. 합성 fixture와 가상 시각이며 이 모듈·검사의 실행 결과가 아닙니다. Terraform 코드를 실행하지 않았습니다.
          </span>
        </span>
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-13 text-ink-2">
          데모 시나리오
          <select
            className={field}
            value={scenario}
            onChange={(e) => {
              setScenario(e.target.value as Status);
              setSelected("");
            }}
          >
            {Object.entries(words).map(([k, v]) => (
              <option key={k} value={k}>
                {v} ({k})
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-13 text-ink-2">
          단계 상태 필터
          <select className={field} value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">전체</option>
            {Object.entries(words).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
      </div>
      {!run ? (
        <State {...r} />
      ) : (
        <>
          <p className="text-13 text-ink-2">
            정적 분석 / mock 실행 / 실제 관측은 서로 다릅니다. 현재 공급 계층:{" "}
            {run.mode} · 실제 실행: {run.execution_occurred ? "있음" : "없음"}
          </p>
          <p className="text-13 text-ink-3">
            실행 ID: {run.run_id} · 결과: {words[run.status]}
          </p>
          <details className="rounded-r10 border border-line px-3 py-2">
            <summary className="cursor-pointer text-14 font-semibold">입력·환경·정책 (재실행 기능 없음)</summary>
            <dl className="mt-2 break-all text-13">
              <dt className="text-ink-3">입력 digest</dt>
              <dd>{run.input_digest}</dd>
              <dt className="mt-1 text-ink-3">manifest digest</dt>
              <dd>{run.manifest_digest}</dd>
              <dt className="mt-1 text-ink-3">이미지 digest</dt>
              <dd>{run.environment.image_digest}</dd>
              <dt className="mt-1 text-ink-3">정책</dt>
              <dd>{run.environment.policy_version}</dd>
              <dt className="mt-1 text-ink-3">도구</dt>
              <dd>{run.environment.terraform_version}</dd>
              <dt className="mt-1 text-ink-3">mock</dt>
              <dd>{run.environment.mock_version ?? "없음"}</dd>
              <dt className="mt-1 text-ink-3">lockfile</dt>
              <dd>{run.environment.lockfile_digest ?? "기록 없음"}</dd>
            </dl>
          </details>
          <p className="text-13 text-ink-3">단계 {run.stages?.length ?? 0}개{stages.length > 100 ? " · 첫 100개 단계 표시 · 필터로 좁혀 주세요" : ""}</p>
          <ol className="space-y-2">
            {stages.slice(0, 100).map((s) => (
              <li className="rounded-r10 border border-line p-3" key={s.id}>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    onClick={() => setSelected(s.evidence_ids?.[0] ?? "")}
                    className="font-mono text-14 font-semibold text-brand-text underline"
                  >
                    {s.name} · {words[s.status]}
                  </button>
                  <span className={`inline-flex h-6 items-center rounded-full px-2 text-12 font-semibold ${statusTone[s.status]}`}>{words[s.status]}</span>
                </div>
                <p className="mt-1 font-mono text-12 text-ink-2">
                  {s.started_at ?? "시작 기록 없음"} → {s.finished_at ?? "완료 기록 없음"}
                </p>
                <p className="text-13 text-ink-3">
                  가상 소요 시간:{" "}
                  {s.started_at && s.finished_at
                    ? `${Date.parse(s.finished_at) - Date.parse(s.started_at)}ms`
                    : "측정 기록 없음"}
                </p>
              </li>
            ))}
          </ol>
          <h3 className="text-16 font-semibold">합성 관측 그래프 (실제 실행 아님)</h3>
          <GraphCanvas
            label="합성 관측 그래프 (실제 실행 아님)"
            nodes={graphNodes}
            edges={graphEdges}
            onCenter={(address) =>
              setSelected(
                run.nodes?.find((n) => n.id === address)?.evidence_ids[0] ?? "",
              )
            }
            centerLabel="합성 근거 보기"
          />
          <ul aria-label="합성 리소스 목록" className="flex flex-wrap gap-2">
            {run.nodes?.map((n) => (
              <li key={n.id}>
                <button
                  className="inline-flex min-h-11 items-center rounded-r6 border border-brand/40 bg-surface px-3 font-mono text-13 text-brand-text hover:bg-brand-soft"
                  onClick={() => setSelected(n.evidence_ids[0])}
                >
                  {n.resource_type} · {n.id} 근거
                </button>
              </li>
            ))}
          </ul>
          {!run.nodes?.length && (
            <p className="rounded-r10 border border-dashed border-line-strong px-4 py-3 text-13 text-ink-2">관측 리소스 없음 — 성공한 리소스를 임의로 채우지 않습니다.</p>
          )}
          <aside aria-label="비밀 제거된 이벤트 근거" className="rounded-r10 bg-canvas p-3">
            <h3 className="text-14 font-semibold">구조화된 근거 (원문 로그 없음)</h3>
            {run.evidence
              ?.filter((e) => !selected || e.id === selected)
              .map((e) => (
                <p key={e.id} className="font-mono text-12">
                  {e.id}: {e.code} · 비밀값 제외
                </p>
              ))}
          </aside>
        </>
      )}
    </section>
  );
}
