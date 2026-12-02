"use client";
import { ReuseEvidence } from "./reuse-evidence";
import { useState } from "react";
import Link from "next/link";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import type { components } from "@/api/generated/schema";
import { GraphCanvas } from "./graph/graph-canvas";
import { State } from "./live-shared";
import { FileChanges, LineageDetail, comparisonWords, nodeHref, relationWords } from "./lineage-detail";
import { parseKindCounts } from "@/lib/aggregate";
import { Segmented } from "./ui/segmented";
import { Term } from "./ui/term";
import { buttonVariants } from "./ui/button";

type Node = components["schemas"]["LineageNode"];
export function TrustExplorer({
  owner,
  name,
  version,
  versions,
}: {
  owner: string;
  name: string;
  version: string;
  versions: string[];
}) {
  const [direction, setDirection] = useState<"ancestors" | "descendants">(
    "ancestors",
  );
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [relation, setRelation] = useState("");
  const [selected, setSelected] = useState("");
  const path = { owner, name };
  const root = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}/lineage", {
          params: { path, query: { version } },
          signal,
        }),
      ),
    `${owner}/${name}/${version}`,
  );
  const graph = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}/lineage/graph", {
          params: { path, query: { version, direction, offset, limit: 20 } },
          signal,
        }),
      ),
    `${owner}/${name}/${version}/${direction}/${offset}`,
  );
  const all = [
    ...new Map(
      [...(root.data ? [root.data] : []), ...(graph.data?.nodes ?? [])].map(
        (n) => [n.ref.id, n],
      ),
    ).values(),
  ];
  const nodes = all.filter(
    (n) =>
      (!relation || n.relation === relation) &&
      `${n.ref.owner}/${n.ref.name} ${n.ref.version}`
        .toLowerCase()
        .includes(search.toLowerCase()),
  );
  const ids = new Set(nodes.map((n) => n.ref.id));
  const chosen = all.find((n) => n.ref.id === selected);
  return (
    <div className="space-y-6">
      <section aria-label="신뢰 계보" className="space-y-3">
        <h2 className="text-20 font-semibold">출처·<Term k="계보">계보</Term> 탐색</h2>
        <p className="text-14 text-ink-2">
          파일 동일성, 서명 유효성, 보안 위험은 별개의 근거입니다. 게시자는 코드
          작성자와 다를 수 있습니다.
        </p>
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
          <div className="min-w-0 space-y-3 rounded-r10 border border-line bg-surface p-4">
            <div>
              <h3 className="text-16 font-semibold">
                {chosen ? `${chosen.ref.name}@${chosen.ref.version} 선택됨` : `${version} 계보`}
              </h3>
              <p className="mt-1 text-13 text-ink-3">
                계보 그래프 · 노드를 누르면 오른쪽에 상세가 보입니다
                {graph.data ? ` (접근 가능한 노드 ${graph.data.total}개${graph.data.truncated ? " · 탐색 상한 도달" : ""})` : ""}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Segmented
                label="탐색 방향"
                value={direction}
                onChange={(v) => {
                  setDirection(v);
                  setOffset(0);
                }}
                options={[
                  { value: "ancestors", label: "원본 방향" },
                  { value: "descendants", label: "파생 방향" },
                ]}
              />
              <input
                aria-label="노드 검색"
                placeholder="노드 검색"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="h-ctl-md min-w-0 flex-[1_1_10rem] rounded-r6 border border-line-strong bg-surface px-3 text-14"
              />
              <select
                aria-label="관계"
                value={relation}
                onChange={(e) => setRelation(e.target.value)}
                className="h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14"
              >
                <option value="">전체 관계</option>
                {Object.entries(relationWords).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </div>
            {!root.data ? (
              <State {...root} />
            ) : !graph.data ? (
              <State {...graph} />
            ) : (
              <>
                <GraphCanvas
                  label="원본·파생 신뢰 그래프"
                  nodes={nodes.map((n) => ({
                    id: n.ref.id,
                    address: `${n.ref.owner}/${n.ref.name}@${n.ref.version}`,
                    type: n.relation,
                    metadata: { comparison: comparisonWords[n.comparison.status] },
                  }))}
                  edges={graph.data.edges
                    .filter((e) => ids.has(e.parent) && ids.has(e.child))
                    .map((e) => ({
                      id: `${e.parent}:${e.child}`,
                      source: e.parent,
                      target: e.child,
                      type: relationWords[e.relation],
                    }))}
                  onCenter={(address) =>
                    setSelected(
                      nodes.find(
                        (n) =>
                          `${n.ref.owner}/${n.ref.name}@${n.ref.version}` ===
                          address,
                      )?.ref.id ?? "",
                    )
                  }
                  centerLabel="계보 근거 보기"
                />
                <ul aria-label="계보 목록 대체 보기" className="flex flex-wrap gap-2">
                  {nodes.map((n) => (
                    <li key={n.ref.id} className="flex flex-col gap-1">
                      <button
                        className={`inline-flex min-h-11 items-center rounded-r6 border px-3 font-mono text-13 ${selected === n.ref.id ? "border-brand bg-brand-soft text-brand-text" : "border-brand/40 bg-surface text-brand-text hover:bg-brand-soft"}`}
                        onClick={() => setSelected(n.ref.id)}
                      >
                        @{n.ref.owner}/{n.ref.name} {n.ref.version}
                      </button>
                      <span className="text-12 text-ink-3">
                        {relationWords[n.relation]} · {comparisonWords[n.comparison.status]}{" "}
                        <Link className="text-brand-text underline" href={nodeHref(n)}>모듈로 이동</Link>
                      </span>
                    </li>
                  ))}
                </ul>
                {!nodes.length && <p className="text-13 text-ink-3">표시할 노드가 없습니다.</p>}
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    className={buttonVariants({ variant: "secondary", size: "sm" })}
                    disabled={!offset}
                    onClick={() => setOffset(Math.max(0, offset - 20))}
                  >
                    이전 계보
                  </button>
                  <button
                    className={buttonVariants({ variant: "secondary", size: "sm" })}
                    disabled={graph.data.next_offset == null}
                    onClick={() => setOffset(graph.data!.next_offset!)}
                  >
                    다음 계보
                  </button>
                  <span className="text-13 text-ink-3">
                    접근 가능한 노드 {graph.data.total}개
                    {graph.data.truncated ? " · 탐색 상한 도달" : ""}
                  </span>
                </div>
              </>
            )}
          </div>
          <LineageDetail node={chosen} />
        </div>
        {(chosen ?? root.data) && <FileChanges key={(chosen ?? root.data)!.ref.id} node={(chosen ?? root.data)!} />}
      </section>
      <ReuseEvidence owner={owner} name={name} version={version} />
      <VersionCompare
        owner={owner}
        name={name}
        version={version}
        versions={versions}
      />
      <VerificationTimeline owner={owner} name={name} version={version} />
    </div>
  );
}

export function VersionCompare({
  owner,
  name,
  version,
  versions,
}: {
  owner: string;
  name: string;
  version: string;
  versions: string[];
}) {
  const [before, setBefore] = useState(
    versions.find((v) => v !== version) ?? version,
  );
  const [after, setAfter] = useState(version);
  const [offset, setOffset] = useState(0);
  const [filter, setFilter] = useState("");
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}/trust/compare", {
          params: { path: { owner, name }, query: { before, after, offset } },
          signal,
        }),
      ),
    `${owner}/${name}/${before}/${after}/${offset}`,
  );
  const changes =
    r.data?.changes?.filter((c) => !filter || c.change === filter) ?? [];
  return (
    <section className="space-y-3" aria-label="버전 비교">
      <h2 className="text-20 font-semibold">버전별 리소스·위험 비교</h2>
      <div className="flex flex-wrap gap-4">
        {(["A", "B"] as const).map((side) => (
          <label key={side}>
            버전 {side}{" "}
            <select
              className="h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14"
              value={side === "A" ? before : after}
              onChange={(e) => {
                (side === "A" ? setBefore : setAfter)(e.target.value);
                setOffset(0);
              }}
            >
              {versions.map((v) => (
                <option key={v}>{v}</option>
              ))}
            </select>
          </label>
        ))}
        <label>
          변경 필터{" "}
          <select className="h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14" value={filter} onChange={(e) => setFilter(e.target.value)}>
            {["", "added", "removed", "modified", "unchanged", "uncertain"].map(
              (v) => (
                <option key={v} value={v}>
                  {v || "전체"}
                </option>
              ),
            )}
          </select>
        </label>
      </div>
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          <p>{r.data.interpretation}</p>
          <p>
            원본 파일:{" "}
            {r.data.manifest_equal == null
              ? "확인 불가"
              : r.data.manifest_equal
                ? "동일"
                : "다름"}{" "}
            · 분석 조건:{" "}
            {r.data.tool_conditions_equal ? "동일" : "상이하거나 미확인"}
          </p>
          {(r.data.reasons ?? []).map((x) => (
            <p key={x} role="status" className="rounded-r10 bg-sev-medium-bg px-4 py-3 text-14 text-sev-medium-fg">
              {x === "INCOMPLETE_ANALYSIS"
                ? "불완전한 분석 — 위험 감소를 확정할 수 없습니다."
                : "도구·규칙 조건이 다르거나 기록이 부족합니다."}
            </p>
          ))}
          <DivergingCounts counts={r.data.counts ?? {}} items={r.data.count_items} />
          <GraphCanvas
            label="버전 변경 리소스"
            nodes={changes
              .filter((c) => c.kind === "resource")
              .map((c) => ({
                id: c.key,
                address: c.after?.address ?? c.before?.address ?? c.key,
                type: c.change,
                file_path: c.after?.file ?? c.before?.file,
                line_start: c.after?.line ?? c.before?.line,
              }))}
          />
          <ul aria-label="버전 변경 목록">
            {changes.map((c) => (
              <li
                className="border-b py-2 break-all"
                key={`${c.kind}:${c.key}`}
              >
                <details>
                  <summary>
                    {c.kind} · {c.change} ·{" "}
                    {c.after?.address ?? c.before?.address ?? c.key}
                  </summary>
                  <p>
                    이전: {c.before?.file}:{c.before?.line} ·{" "}
                    {c.before?.severity}
                  </p>
                  <p>
                    이후: {c.after?.file}:{c.after?.line} · {c.after?.severity}{" "}
                    · {c.after?.rule ?? c.before?.rule}
                  </p>
                  {r.data?.after_scan && (
                    <Link href={`/scans/${r.data.after_scan}`}>
                      검사 근거 확인
                    </Link>
                  )}
                </details>
              </li>
            ))}
          </ul>
          <button
            disabled={!offset}
            onClick={() => setOffset(Math.max(0, offset - 50))}
          >
            이전 변경
          </button>{" "}
          ·{" "}
          <button
            disabled={r.data.next_offset == null}
            onClick={() => setOffset(r.data!.next_offset!)}
          >
            다음 변경
          </button>
        </>
      )}
    </section>
  );
}
const kindLabels: Record<string, string> = { resource: "리소스", edge: "연결", finding: "탐지" };
/** counts 키 `kind:change`(예: resource:added)를 종류별로 나눠 삭제(왼쪽)·추가(오른쪽) 막대로 그린다. */
function DivergingCounts({ counts, items }: { counts: Record<string, number>; items?: { kind: string; change: string; count: number }[] }) {
  const [table, setTable] = useState(false);
  // 서버가 kind·change 를 나눠 준 값이 있으면 문자열을 파싱하지 않고 그대로 쓴다(없으면 옛 서버: 키를 첫 콜론에서 나눈다).
  const rows = items?.length
    ? items.reduce((m, i) => m.set(i.kind, { ...(m.get(i.kind) ?? {}), [i.change]: i.count }), new Map<string, Record<string, number>>())
    : parseKindCounts(counts);
  if (!rows.size) return null;
  const max = Math.max(1, ...[...rows.values()].flatMap((r) => [r.added ?? 0, r.removed ?? 0]));
  return (
    <div className="rounded-r10 border border-line bg-surface p-4" role="group" aria-label="변경 요약">
      <div className="mb-3 flex justify-end"><Segmented label="변경 요약 보기 방식" value={table ? "table" : "chart"} onChange={(v) => setTable(v === "table")} options={[{ value: "chart", label: "차트" }, { value: "table", label: "표로 보기" }]} /></div>
      {table ? (
        <table className="w-full text-13">
          <thead><tr>{["종류", "삭제", "추가", "변경", "불확실", "동일(숨김)"].map((h) => <th key={h} className="py-2 text-left font-semibold text-ink-3">{h}</th>)}</tr></thead>
          <tbody>{[...rows].map(([kind, r]) => <tr key={kind} className="border-t border-line"><td className="py-2">{kindLabels[kind] ?? kind}</td>{[r.removed, r.added, r.modified, r.uncertain, r.unchanged].map((n, i) => <td key={i} className="tabular-nums">{n ?? 0}</td>)}</tr>)}</tbody>
        </table>
      ) : (<>
      <ul className="mb-3 flex gap-4 text-13 text-ink-2">
        <li className="flex items-center gap-1.5"><i className="h-3 w-3 rounded-sm bg-sev-critical" />삭제</li>
        <li className="flex items-center gap-1.5"><i className="h-3 w-3 rounded-sm bg-ok" />추가</li>
      </ul>
      <ul className="space-y-2">
        {[...rows].map(([kind, r]) => (
          <li key={kind} className="grid grid-cols-[4rem_minmax(0,1fr)_auto] items-center gap-3 text-13">
            <span className="font-semibold text-ink">{kindLabels[kind] ?? kind}</span>
            <span className="grid grid-cols-2 items-center" role="img" aria-label={`삭제 ${r.removed ?? 0}, 추가 ${r.added ?? 0}, 불확실 ${r.uncertain ?? 0}`}>
              <span className="flex justify-end border-r border-line-strong pr-px"><i className="block h-3 rounded-l-sm bg-sev-critical" style={{ width: `${((r.removed ?? 0) / max) * 100}%` }} /></span>
              <span><i className="block h-3 rounded-r-sm bg-ok" style={{ width: `${((r.added ?? 0) / max) * 100}%` }} /></span>
            </span>
            <span className="whitespace-nowrap text-ink-3">삭제 {r.removed ?? 0} · 추가 {r.added ?? 0} · 변경 {r.modified ?? 0}{r.uncertain != null && ` · 불확실 ${r.uncertain}`}{r.unchanged != null && ` · 동일 ${r.unchanged} 숨김`}</span>
          </li>
        ))}
      </ul>
      </>)}
    </div>
  );
}
export function VerificationTimeline({
  owner,
  name,
  version,
}: {
  owner: string;
  name: string;
  version: string;
}) {
  const [filter, setFilter] = useState("");
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}/trust/timeline", {
          params: { path: { owner, name }, query: { version } },
          signal,
        }),
      ),
    `${owner}/${name}/${version}`,
  );
  const policy = useApi(
    async (signal) =>
      r.data?.scan_id
        ? {
            observedAt: r.data.observed_at,
            response: await unwrap(
              api.GET("/api/scans/{scan_id}/attestations", {
                params: {
                  path: { scan_id: r.data.scan_id },
                  query: { version_id: r.data.version_id },
                },
                signal,
              }),
            ),
          }
        : null,
    `${owner}/${name}/${version}/${r.data?.scan_id ?? "none"}/${r.data?.version_id ?? "none"}/${r.data?.observed_at ?? "none"}/attestation-policy`,
  );
  const response = policy.data?.response;
  const attestation =
    policy.data?.observedAt === r.data?.observed_at &&
    response?.scan_id === r.data?.scan_id &&
    response?.version_id === r.data?.version_id
      ? response
      : undefined;
  const signatureStatus =
    attestation?.status === "unsigned"
      ? attestation.policy_enabled === false
        ? "서명 비활성"
        : attestation.policy_enabled === true
          ? "서명 없음"
          : "검증 상태 확인 불가"
      : (attestation?.status ??
        (r.data?.signature_status === "unsigned"
          ? "unsigned"
          : "검증 상태 확인 불가"));
  const statusNote = attestation
    ? attestation.policy_enabled === false && attestation.status !== "unsigned"
      ? " (서명 비활성)"
      : ""
    : " (서명 정책 확인 불가)";
  return (
    <section className="my-4 space-y-3 rounded-r10 border border-line bg-surface p-4 text-14" aria-label="검증 타임라인">
      <h2 className="text-16 font-semibold">검증 타임라인</h2>
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          <p>
            현재 서명 상태: {signatureStatus}
            {statusNote} · 조회 시각 {r.data.observed_at}
          </p>
          {attestation?.reasons?.length ? (
            <p>검증 근거: {attestation.reasons.join(", ")}</p>
          ) : null}
          <p>서명이 유효해도 보안 위험이 없다는 뜻은 아닙니다.</p>
          <label>
            이벤트 검색{" "}
            <input
              className="h-ctl-sm rounded-r6 border border-line-strong bg-surface px-2 text-13"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </label>
          <ol>
            {(r.data.events ?? [])
              .filter((e) => `${e.stage} ${e.status}`.includes(filter))
              .map((e) => (
                <li key={e.id} className="ml-1 border-l-2 border-brand p-3 pl-4 text-13 break-all">
                  <strong>
                    {e.stage} · {e.status}
                  </strong>
                  <p>
                    <time>{e.at}</time> · {e.time_basis}
                  </p>
                  <p>주체: {e.actor ?? "기록 없음"}</p>
                  <p>대상 digest: {e.digest ?? "기록 없음"}</p>
                  {e.evidence && <Link href={e.evidence}>검사·시도 이력</Link>}
                </li>
              ))}
          </ol>
          {!r.data.events?.length && <p>기록된 이벤트가 없습니다.</p>}
          <p>시각 기록 없음: {r.data.unrecorded?.join(", ")}</p>
        </>
      )}
    </section>
  );
}
