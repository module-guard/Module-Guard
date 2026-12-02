"use client";
import { useState } from "react";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import type { components } from "@/api/generated/schema";
import { GraphCanvas } from "./graph/graph-canvas";
import { State } from "./live-shared";
import { CodeEvidence } from "./code-evidence";
import { buttonVariants } from "./ui/button";
export function RiskPaths({ id }: { id: string }) {
  const [severity, setSeverity] = useState<components["schemas"]["Severity"]>(),
    [rule, setRule] = useState(""),
    [resource, setResource] = useState(""),
    [offset, setOffset] = useState(0),
    [selected, setSelected] = useState("");
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/scans/{scan_id}/risk-paths", {
          params: {
            path: { scan_id: id },
            query: {
              severity,
              rule: rule || undefined,
              resource: resource || undefined,
              offset,
            },
          },
          signal,
        }),
      ),
    `${id}/${severity}/${rule}/${resource}/${offset}`,
  );
  const paths = r.data?.paths ?? [],
    chosen = paths.find((p) => p.finding_id === selected) ?? paths[0];
  return (
    <section aria-label="정적 위험 경로" className="space-y-4">
      <h2 className="text-20 font-semibold">위험 경로·코드 근거</h2>
      <p className="text-13 text-ink-3">
        정적 추론이며 실제 실행·통신을 관측한 결과가 아닙니다. 민감값 내용은
        표시하지 않습니다.
      </p>
      <div className="flex flex-wrap items-center gap-3 text-13 text-ink-2">
        <label>
          심각도{" "}
          <select className="h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14"
            value={severity ?? ""}
            onChange={(e) => {
              setSeverity((e.target.value || undefined) as typeof severity);
              setOffset(0);
            }}
          >
            {["", "CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO", "UNKNOWN"].map(
              (v) => (
                <option key={v} value={v}>
                  {v || "전체"}
                </option>
              ),
            )}
          </select>
        </label>
        <label>
          규칙{" "}
          <input
            className="h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14"
            value={rule}
            onChange={(e) => {
              setRule(e.target.value);
              setOffset(0);
            }}
          />
        </label>
        <label>
          리소스 주소{" "}
          <input
            className="h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14"
            value={resource}
            onChange={(e) => {
              setResource(e.target.value);
              setOffset(0);
            }}
          />
        </label>
      </div>
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          {r.data.incomplete && (
            <p role="status" className="rounded-r10 bg-sev-medium-bg px-4 py-3 text-14 text-sev-medium-fg">
              부분 분석 또는 분석 상태 미확인 — 경로 누락 가능성이 있습니다.
            </p>
          )}
          <ul aria-label="위험 경로 목록" className="space-y-2">
            {paths.map((p) => (
              <li key={p.finding_id}>
                <button
                  className={`min-h-11 w-full rounded-r10 border px-4 py-2 text-left text-14 ${chosen?.finding_id === p.finding_id ? "border-brand bg-brand-soft" : "border-line bg-surface hover:bg-canvas"}`}
                  onClick={() => setSelected(p.finding_id)}
                >
                  {p.severity} · {p.rule} ·{" "}
                  {p.location.address ?? "주소 미확인"}
                </button>
              </li>
            ))}
          </ul>
          {!paths.length && (
            <p>이 조건의 진단 근거가 없습니다. 안전성을 보증하지 않습니다.</p>
          )}
          {chosen && (
            <>
              <p className="text-16 font-semibold">{chosen.interpretation}</p>
              <ol aria-label="공격 경로 단계" className="flex flex-wrap items-stretch gap-2">
                {(chosen.nodes ?? []).slice(0, 8).map((n, i, all) => (
                  <li key={`${n.id ?? i}`} className="flex items-center gap-2">
                    <span className={`rounded-r10 border bg-surface px-3 py-2 font-mono text-12 ${i === all.length - 1 ? "border-sev-critical" : i ? "border-sev-high" : "border-line"}`}>
                      <span className="mr-2 inline-flex h-5 w-5 items-center justify-center rounded-full bg-brand text-12 font-semibold text-white">{i + 1}</span>
                      {(n as { address?: string }).address ?? n.id}
                    </span>
                    {i < all.length - 1 && <span aria-hidden className="text-ink-3">→</span>}
                  </li>
                ))}
              </ol>
              <GraphCanvas
                label="선택한 위험 근거 연결"
                nodes={chosen.nodes}
                edges={chosen.edges?.map((e) => ({
                  ...e,
                  target: e.target ?? null,
                  metadata: { resolved: e.resolved, basis: e.basis },
                }))}
              />
              <aside
                aria-label="코드 근거"
                className="break-all rounded-r10 border border-line bg-surface p-4 text-14"
              >
                <h3>
                  {chosen.rule} · {chosen.severity}
                </h3>
                <p>
                  소스: {chosen.location.file ?? "파일 미확인"}:
                  {chosen.location.line ?? "줄 미확인"}
                </p>
                <p>리소스: {chosen.location.address}</p>
                <p>권장 조치 근거: {chosen.recommendation ?? "기록 없음"}</p>
                {chosen.truncated && <p>주변 연결 표시 상한에 도달했습니다.</p>}
                <div className="mt-3">
                  <CodeEvidence
                    key={chosen.finding_id}
                    scanId={id}
                    target={{ file: chosen.location.file, line: chosen.location.line, address: chosen.location.address }}
                    steps={(chosen.nodes ?? []) as { address?: string }[]}
                  />
                </div>
              </aside>
              <ul aria-label="위험 연결 표 대체 보기" className="space-y-1 text-13 text-ink-2">
                {chosen.edges?.map((e) => (
                  <li key={e.id}>
                    {e.type} ·{" "}
                    {e.basis === "rule_evidence"
                      ? "규칙이 인용한 근거"
                      : "정적 인접 연결"}{" "}
                    · {e.resolved ? "대상 해석됨" : "대상 해석 불가"}
                  </li>
                ))}
              </ul>
            </>
          )}
          <div className="flex gap-2">
            <button className={buttonVariants({ variant: "secondary", size: "sm" })} disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 20))}>
              이전 위험
            </button>
            <button className={buttonVariants({ variant: "secondary", size: "sm" })} disabled={r.data.next_offset == null} onClick={() => setOffset(r.data!.next_offset!)}>
              다음 위험
            </button>
          </div>
        </>
      )}
    </section>
  );
}
