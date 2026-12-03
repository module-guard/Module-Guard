"use client";
import { collectFlowPages } from "./graph/flow-pages";
import { DependencyGraph } from "./graph/dependency-graph";
import { FlowGraph, TraceGraph, AttackGraph } from "./graph/flow-graph";
import { useState, useRef, useEffect } from "react";
import { api, unwrap } from "@/api/client";
import type { components } from "@/api/generated/schema";
import { useApi } from "@/api/hooks";
import { ChevronDown, Lock, LockOpen } from "lucide-react";
import { countBy } from "@/lib/aggregate";
import { ChartLegend, Sankey, type SankeyLink } from "./scan-visuals";
import { Donut } from "./ui/charts";
import { Button } from "./ui/button";
import { Term } from "./ui/term";
import { StatTile } from "./ui/card";
import { Panel, State, Badge, Pager, FindingView, type Finding } from "./live-shared";
import { Heatmap, Notice } from "./scan-visuals";
import { Segmented } from "./ui/segmented";
import { EmptyState, Skeleton } from "./ui/states";
import { CodeEvidence } from "./code-evidence";
type Severity = components["schemas"]["Severity"];
const path = (id: string) => ({ scan_id: id });
/** 디자인 gjOYt "차트 상태 — 로딩": 제목 + 골격 카드. 완료되면 같은 자리를 실제 차트가 채운다. */
function ChartLoading() {
  return (
    <section role="status" aria-busy="true" aria-label="차트 로딩" className="my-4 rounded-r10 border border-line bg-surface p-4">
      <p className="text-16 font-semibold">불러오는 중…</p>
      <p className="text-13 text-ink-3">차트 로딩</p>
      <div className="mt-4 space-y-2 rounded-r10 border border-line p-3">
        <Skeleton className="h-3 w-1/3" />
        <Skeleton className="h-3 w-full" />
        <Skeleton className="h-3 w-2/3" />
      </div>
    </section>
  );
}

type Aggregate = components["schemas"]["FindingAggregate"];
/** 파일 칸 이름: 이름이 겹치지 않으면 파일 이름만, 겹치면 경로를 쓴다. */
function fileLabels(paths: (string | null)[]) {
  const base = (p: string | null) => (p ? p.split("/").pop()! : "(파일 없음)");
  const dup = new Set(paths.map(base).filter((n, i, all) => all.indexOf(n) !== i));
  return new Map(paths.map((p) => [p, dup.has(base(p)) && p ? p.replace(/^\//, "") : base(p)]));
}

function FindingHeat({ summary, onPick }: { summary: { data?: Aggregate; error?: string; retry?: () => void }; onPick: (rule: string) => void }) {
  const [table, setTable] = useState(false);
  if (!summary.data) return summary.error ? <State {...summary} /> : <ChartLoading />;
  const d = summary.data;
  if (!d.total) return null;
  const rules = (d.rules ?? []).slice(0, 8);
  const files = (d.files ?? []).slice(0, 6);
  if (!rules.length) return null;
  const names = fileLabels(files.map((f) => f.file_path ?? null));
  const cell = (rule: string, label: string) => {
    const file = files.find((f) => names.get(f.file_path ?? null) === label);
    return (d.cells ?? []).find((c) => c.rule_id === rule && (c.file_path ?? null) === (file?.file_path ?? null))?.count ?? 0;
  };
  const cols = files.map((f) => names.get(f.file_path ?? null)!);
  const top = rules[0];
  return (
    <section aria-label="규칙 × 파일 히트맵" className="my-4 rounded-r10 border border-line bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-16 font-semibold">{top.rule_id}가 파일 {top.file_count}곳에 {top.count}건 몰려 있습니다</h2>
          <p className="mt-1 text-13 text-ink-3">규칙 × 파일 히트맵 · 칸을 누르면 해당 규칙의 탐지 목록으로 이동합니다</p>
        </div>
        <Segmented value={table ? "table" : "chart"} onChange={(v) => setTable(v === "table")} label="히트맵 보기 방식" options={[{ value: "chart", label: "차트" }, { value: "table", label: "표로 보기" }]} />
      </div>
      <div className="mt-4">
        {table ? (
          <table className="w-full text-13">
            <thead><tr><th className="py-2 text-left text-ink-3">규칙</th><th className="text-left text-ink-3">파일</th><th className="text-right text-ink-3">건수</th></tr></thead>
            <tbody>
              {rules.flatMap((rule) => cols.map((fl) => [rule.rule_id, fl, cell(rule.rule_id, fl)] as const)).filter(([, , n]) => n > 0).map(([rule, fl, n]) => (
                <tr key={rule + fl} className="border-t border-line"><td className="py-2 font-mono text-12">{rule}</td><td>{fl}</td><td className="text-right tabular-nums">{n}</td></tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Heatmap rows={rules.map((r) => r.rule_id)} cols={cols} cell={cell} onCell={(rule) => onPick(rule)} />
        )}
      </div>
      <div className="mt-4">
        <Notice tone="info" title={`집계 범위: 탐지 ${d.total.toLocaleString("ko-KR")}건 전체`}>
          서버가 이 조건의 모든 탐지를 센 값입니다. 위 {rules.length}개 규칙·{files.length}개 파일만 그립니다
          {(d.omitted_rules ?? 0) > 0 || (d.omitted_files ?? 0) > 0 ? `(그 밖의 규칙 ${d.omitted_rules ?? 0}개·파일 ${d.omitted_files ?? 0}개는 목록에서 확인)` : ""}.
        </Notice>
      </div>
    </section>
  );
}

function RuleGroup({ rule, items, open, total }: { rule: string; items: Finding[]; open: boolean; total?: { count: number; resource_count: number } }) {
  const first = items[0];
  const resources = new Set(items.map((f) => f.resource || f.file_path)).size;
  return (
    <details open={open} className="group my-3 rounded-r10 border border-line bg-surface">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-3 px-4 py-3 [&::-webkit-details-marker]:hidden">
        <ChevronDown size={16} aria-hidden className="shrink-0 -rotate-90 text-ink-3 transition group-open:rotate-0" />
        <Badge value={first.severity} />
        <code className="text-13 text-ink-2">{rule}</code>
        <span className="min-w-0 flex-1 text-14 font-semibold">{first.title}</span>
        <span className="text-13 text-ink-3">{total ? `리소스 ${total.resource_count}개 · 탐지 ${total.count}건 (이 페이지 ${items.length}건)` : `이 페이지: 리소스 ${resources}개 · 탐지 ${items.length}건`}</span>
      </summary>
      <div className="border-t border-line px-2">
        {items.map((f) => <FindingView key={f.id} finding={f} flat />)}
      </div>
    </details>
  );
}

export function FindingsTab({
  id,
  scanner,
  examples = 0,
}: {
  id: string;
  scanner: "checkov" | "source_trust" | "correlation";
  /** 이 도구가 예제·테스트에서 찾은 건수. 0이면 구분 버튼을 숨긴다. */
  examples?: number;
}) {
  const [offset, setOffset] = useState(0);
  const [scope, setScope] = useState<"MODULE" | "EXAMPLE">("MODULE");
  const [severity, setSeverity] = useState<Severity>();
  const [ruleId, setRuleId] = useState("");
  const [resourceType, setResourceType] = useState("");
  const [selected, setSelected] = useState("");
  const r = useApi(
    (s) =>
      scanner === "correlation"
        ? unwrap(
            api.GET("/api/scans/{scan_id}/correlations", {
              signal: s,
              params: {
                path: path(id),
                query: { severity, limit: 20, offset },
              },
            }),
          )
        : unwrap(
            api.GET("/api/scans/{scan_id}/findings", {
              signal: s,
              params: {
                path: path(id),
                query: {
                  scanner,
                  severity,
                  scope,
                  rule_id: ruleId || undefined,
                  resource_type: resourceType || undefined,
                  limit: 20,
                  offset,
                },
              },
            }),
          ),
    `${id}:${scanner}:${severity}:${scope}:${offset}:${ruleId}:${resourceType}`,
  );
  // 같은 조건의 전체 집계(서버). 히트맵·규칙 묶음 합계·페이지 총 개수가 모두 이 값을 쓴다.
  const summary = useApi(
    (s) =>
      scanner === "correlation"
        ? Promise.resolve(undefined)
        : unwrap(
            api.GET("/api/scans/{scan_id}/findings/summary", {
              signal: s,
              params: { path: path(id), query: { scanner, severity, scope, rule_id: ruleId || undefined, resource_type: resourceType || undefined, max_rules: 50, max_files: 6 } },
            }),
          ),
    `summary:${id}:${scanner}:${severity}:${scope}:${ruleId}:${resourceType}`,
  );
  const totals = new Map((summary.data?.rules ?? []).map((x) => [x.rule_id, x]));
  const groups = scanner === "correlation" || !r.data ? [] : [...r.data.reduce((m, f) => m.set(f.rule_id, [...(m.get(f.rule_id) ?? []), f]), new Map<string, Finding[]>())];
  const field = "h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14 placeholder:text-ink-3 focus-visible:border-brand focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/30";
  return (
    <>
      <div className="mt-4 flex flex-wrap items-center gap-2">
        {examples > 0 && scanner !== "correlation" && (
          <div className="inline-flex gap-1 rounded-r6 bg-line p-1" role="group" aria-label="탐지 위치">
            {(
              [
                ["MODULE", "모듈 본체"],
                ["EXAMPLE", `예제에서 ${examples}건`],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                aria-pressed={scope === value}
                className={`h-ctl-sm whitespace-nowrap rounded-r6 px-3 text-13 ${scope === value ? "bg-surface font-semibold text-brand-text shadow-sm" : "text-ink-2"}`}
                onClick={() => {
                  setScope(value);
                  setOffset(0);
                }}
              >
                {label}
              </button>
            ))}
          </div>
        )}
        {scanner !== "correlation" && (
          <>
            <input
              className={`${field} min-w-0 flex-[1_1_12rem]`}
              aria-label="Rule ID 필터"
              placeholder="Rule ID"
              value={ruleId}
              onChange={(e) => {
                setRuleId(e.target.value);
                setOffset(0);
              }}
            />
            <input
              className={`${field} min-w-0 flex-[1_1_12rem]`}
              aria-label="Resource type 필터"
              placeholder="Resource type"
              value={resourceType}
              onChange={(e) => {
                setResourceType(e.target.value);
                setOffset(0);
              }}
            />
          </>
        )}
        <select
          className={`${field} min-w-0`}
          aria-label="Severity"
          value={severity || ""}
          onChange={(e) => {
            setSeverity((e.target.value as Severity) || undefined);
            setOffset(0);
          }}
        >
          {["", "CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO", "UNKNOWN"].map(
            (x) => (
              <option key={x} value={x}>
                {x || "전체 위험도"}
              </option>
            ),
          )}
        </select>
      </div>
      {scanner !== "correlation" && (
        <FindingHeat summary={summary} onPick={(rule) => { setRuleId(rule); setOffset(0); }} />
      )}
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          {scanner === "correlation"
            ? r.data.map((f) => (
                <FindingView key={f.id} finding={f} onOpen={() => setSelected(f.id)} />
              ))
            : groups.map(([rule, items], i) => <RuleGroup key={rule} rule={rule} items={items} open={i === 0 || groups.length <= 5} total={totals.get(rule)} />)}
          {!r.data.length && (
            <EmptyState
              title={scanner === "correlation" ? "연결된 고위험 경로가 발견되지 않았습니다." : "탐지된 항목이 없습니다."}
              desc={scanner === "correlation" ? "개별 Checkov 또는 Source Trust 탐지가 존재하더라도 실제 데이터 흐름이나 dependency 근거가 없으면 상관 위험으로 생성하지 않습니다." : undefined}
            />
          )}
          <Pager offset={offset} count={r.data.length} setOffset={setOffset} total={scanner === "correlation" ? undefined : summary.data?.total} />
        </>
      )}
      {selected && (
        <CorrelationDetail
          id={id}
          findingId={selected}
          close={() => setSelected("")}
        />
      )}
    </>
  );
}
function CorrelationDetail({
  id,
  findingId,
  close,
}: {
  id: string;
  findingId: string;
  close: () => void;
}) {
  const r = useApi(
    (s) =>
      unwrap(
        api.GET("/api/scans/{scan_id}/correlations/{finding_id}", {
          signal: s,
          params: { path: { scan_id: id, finding_id: findingId } },
        }),
      ),
    findingId,
  );
  return (
    <section
      role="region"
      aria-label="상관 분석 근거"
      className="my-6 rounded-r10 border border-brand bg-brand-soft p-4"
    >
      <button className="float-right text-brand-text" onClick={close}>
        닫기
      </button>
      <h2>상관 분석 근거 · 영향 경로</h2>
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          <FindingView finding={r.data.finding} />
          <AttackGraph
            steps={r.data.attack_path}
            rule={r.data.finding.rule_id}
            metadata={{ ...r.data.finding.raw_data, ...r.data.evidence }}
          />
          <div className="mt-4">
            <CodeEvidence
              key={findingId}
              scanId={id}
              target={{ file: r.data.finding.file_path, line: r.data.finding.line_start, end: r.data.finding.line_end, address: r.data.finding.resource }}
              steps={r.data.attack_path as { address?: string }[]}
            />
          </div>
          <details className="mt-4">
            <summary>Evidence ID / 경로 메타데이터</summary>
            <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-all text-xs">
              {JSON.stringify(r.data.evidence, null, 2)}
            </pre>
          </details>
        </>
      )}
    </section>
  );
}
export function DependenciesTab({ id, aiPaths = [] }: { id: string; aiPaths?: string[][] }) {
  const r = useApi(
    (s) =>
      unwrap(
        api.GET("/api/scans/{scan_id}/dependencies", {
          signal: s,
          params: { path: path(id) },
        }),
      ),
    id,
  );
  return (
    <>
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          <DependencyGraph id={id} aiPaths={aiPaths} />
          <details className="my-4 rounded-lg border p-4">
            <summary>모듈·Provider 목록</summary>
            <Panel title="Modules">
              {r.data.modules.map((m) => (
                <article
                  key={m.address}
                  className="my-3 border-b border-line pb-3"
                >
                  <code>{m.address}</code>
                  <p className="my-2 break-all">{m.source || "-"}</p>
                  <Badge value={m.source_type} />{" "}
                  <span>
                    {m.source_type === "LOCAL"
                      ? "로컬 모듈"
                      : `${m.version || m.ref || "-"} · ${m.version_type} / ${m.ref_type}`}
                  </span>
                </article>
              ))}
              {!r.data.modules.length && <p>Child module이 없습니다.</p>}
            </Panel>
            <Panel title="Providers">
              {r.data.providers.map((p) => (
                <p key={p.address} className="my-3 break-all">
                  {p.address} · {p.source || "-"} · {p.version || "-"} ·{" "}
                  {p.version_type}{" "}
                  <Badge value={p.official ? "official" : "community"} />{" "}
                  <Badge
                    value={
                      p.version_pinned ? "version_pinned" : "version_unpinned"
                    }
                  />
                </p>
              ))}
              {!r.data.providers.length && <p>Provider 선언이 없습니다.</p>}
            </Panel>
          </details>
          <details className="my-4 rounded-lg border p-4">
            <summary>파싱된 선언 목록</summary>
            <Entities id={id} />
          </details>
        </>
      )}
    </>
  );
}
const entityTypes = ["RESOURCE", "DATA", "VARIABLE", "OUTPUT", "LOCAL", "MODULE", "PROVIDER", "REQUIRED_PROVIDER"] as const;
function Entities({ id }: { id: string }) {
  const [offset, setOffset] = useState(0);
  const [type, setType] = useState<(typeof entityTypes)[number] | "">("");
  const [q, setQ] = useState("");
  const r = useApi(
    (s) =>
      unwrap(
        api.GET("/api/scans/{scan_id}/entities", {
          signal: s,
          params: { path: path(id), query: { offset, limit: 20, entity_type: type || undefined } },
        }),
      ),
    `${id}:${offset}:${type}`,
  );
  const rows = (r.data ?? []).filter((e) => !q || e.address.toLowerCase().includes(q.toLowerCase()));
  return (
    <Panel title="Parsed Entities">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <input
          aria-label="선언 주소 검색"
          placeholder="이 페이지에서 주소 검색 (aws_vpc.main…)"
          className="h-ctl-md min-w-0 flex-[1_1_14rem] rounded-r6 border border-line-strong bg-surface px-3 text-14"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <select
          aria-label="선언 종류"
          className="h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14"
          value={type}
          onChange={(e) => { setType(e.target.value as typeof type); setOffset(0); }}
        >
          <option value="">종류 · 전체</option>
          {entityTypes.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
      </div>
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          <div className="overflow-x-auto rounded-r10 border border-line">
            <table className="w-full text-13">
              <thead><tr>{["이름", "타입", "위치"].map((h) => <th key={h} className="bg-canvas px-4 py-3 text-left font-semibold text-ink-3">{h}</th>)}</tr></thead>
              <tbody>
                {rows.map((e) => (
                  <tr key={e.id} className="border-t border-line">
                    <td className="px-4 py-3 font-mono text-12"><code>{e.address}</code></td>
                    <td className="px-4 py-3"><Badge value={e.entity_type} /></td>
                    <td className="px-4 py-3 font-mono text-12 text-ink-2">{e.file_path}:{e.line_start ?? "-"}</td>
                  </tr>
                ))}
                {!rows.length && <tr><td colSpan={3} className="px-4 py-6 text-center text-ink-3">조건에 맞는 선언이 없습니다.</td></tr>}
              </tbody>
            </table>
          </div>
          <Pager offset={offset} count={r.data.length} setOffset={setOffset} />
        </>
      )}
    </Panel>
  );
}
export function TraceForm({ id }: { id: string }) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [depth, setDepth] = useState(10);
  const [result, setResult] =
    useState<components["schemas"]["FlowTraceResponse"]>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Panel title="Flow Trace">
      <form
        className="space-y-3"
        onSubmit={async (e) => {
          e.preventDefault();
          setError("");
          setResult(undefined);
          setBusy(true);
          try {
            setResult(
              await unwrap(
                api.GET("/api/scans/{scan_id}/flow-trace", {
                  params: {
                    path: path(id),
                    query: { from, to, max_depth: depth },
                  },
                }),
              ),
            );
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <label className="label">
          Source address
          <input
            className="input mt-2"
            required
            value={from}
            onChange={(e) => setFrom(e.target.value)}
            placeholder="module.policy_source.policy"
          />
        </label>
        <label className="label">
          Target address
          <input
            className="input mt-2"
            required
            value={to}
            onChange={(e) => setTo(e.target.value)}
            placeholder="aws_iam_role_policy.admin.policy"
          />
        </label>
        <label className="label">
          최대 깊이
          <input
            className="input mt-2"
            type="number"
            min="1"
            max="30"
            value={depth}
            onChange={(e) => setDepth(Number(e.target.value))}
          />
        </label>
        <button
          className="rounded-lg bg-brand px-4 py-2 text-white"
          disabled={busy}
        >
          {busy ? "조회 중…" : "흐름 추적"}
        </button>
      </form>
      {error && (
        <p role="alert" className="mt-3 text-sev-critical-fg">
          {error}
        </p>
      )}
      {result && (
        <div className="mt-4">
          {!result.found && (
            <p>지정한 탐색 범위에서 연결된 흐름을 찾지 못했습니다.</p>
          )}
          {result.truncated && (
            <p>탐색 한도에 도달했습니다. 결과는 일부 경로입니다.</p>
          )}
          {result.found && (result.paths?.length ?? 0) > 0 && (
            <ol aria-label="추적 경로" className="mb-3 space-y-2">
              {result.paths.slice(0, 3).map((pth, i) => (
                <li key={i} className="flex flex-wrap items-center gap-2">
                  {pth.map((n, j) => (
                    <span key={n.id + j} className="flex items-center gap-2">
                      <span className={`inline-flex h-ctl-sm items-center rounded-r6 border px-2 font-mono text-12 ${j === 0 ? "border-sev-high bg-surface text-sev-high-fg" : "border-brand/40 bg-brand-soft text-brand-text"}`}>{n.address}</span>
                      {j < pth.length - 1 && <span aria-hidden className="text-ink-3">→</span>}
                    </span>
                  ))}
                </li>
              ))}
            </ol>
          )}
          <p className="mb-2 text-13 text-ink-3">탐색 한도에 도달하면 &lsquo;일부 경로&rsquo;임을 표시합니다.</p>
          <TraceGraph key={JSON.stringify(result)} result={result} />
        </div>
      )}
    </Panel>
  );
}
type FlowPage = components["schemas"]["FlowResponse"];
const groupOf = (address: string) => {
  const m = address.match(/^(var|data|local|output|module)\./);
  if (m) return m[1] === "module" ? "module.*" : `${m[1]}.*`;
  return address.split(".")[0] ? `${address.split(".")[0]}.*` : address;
};
/** 흐름 edge 를 실제 2단계 연결로 합친다. 한 edge 의 도착 엔티티(entity_address)에서 다음 edge 가 출발하면 그 엔티티가 "경유"다.
 * 출발 묶음 → 경유 엔티티 묶음 → 다음 도착 묶음. 이어지는 edge 가 없으면 "여기서 끝"으로 남기고, 불투명·해석 불가는 빗금 묶음이다.
 * 값은 연결 경로 수이며 모두 FlowResponse 의 실제 필드에서 온다. */
export function flowLinks(page: Pick<FlowPage, "nodes" | "edges">): SankeyLink[] {
  const byAddr = new Map(page.nodes.map((n) => [n.address, n]));
  const entity = (addr: string) => byAddr.get(addr)?.entity_address ?? addr.split(".").slice(0, 2).join(".");
  const outgoing = new Map<string, typeof page.edges>();
  for (const e of page.edges) outgoing.set(entity(e.source), [...(outgoing.get(entity(e.source)) ?? []), e]);
  const m = new Map<string, SankeyLink>();
  const add = (l: SankeyLink) => {
    const k = `${l.col}|${l.from}|${l.to}|${l.kind}`;
    const prev = m.get(k);
    m.set(k, prev ? { ...prev, value: prev.value + l.value } : l);
  };
  const isOpaque = (e: (typeof page.edges)[number]) => {
    const meta = (e.metadata ?? {}) as Record<string, unknown>;
    const t = byAddr.get(e.target);
    return meta.opaque === true || meta.external === true || meta.resolved === false || !!(t?.opaque || t?.external || t?.resolved === false);
  };
  for (const e of page.edges) {
    const via = groupOf(entity(e.target));
    const next = (outgoing.get(entity(e.target)) ?? []).filter((x) => x.id !== e.id);
    const src = byAddr.get(e.source);
    const kind: SankeyLink["kind"] = isOpaque(e) ? "opaque" : src?.source_category === "DATA_SOURCE" ? "source" : "normal";
    const ends = next.length ? next.map((x) => (isOpaque(x) ? "외부 불투명·해석 불가" : groupOf(x.target))) : [isOpaque(e) ? "외부 불투명·해석 불가" : "여기서 끝"];
    for (const end of ends) {
      const k2: SankeyLink["kind"] = end.includes("불투명") ? "opaque" : kind;
      add({ from: groupOf(e.source), to: via, value: 1, kind: k2, col: 0 });
      add({ from: via, to: end, value: 1, kind: k2, col: 1 });
    }
  }
  return [...m.values()];
}
type FlowChains = components["schemas"]["FlowChainSummary"];
/** 서버가 전체 흐름에서 이어 붙인 띠. 서버 값이 없을 때(아직 배포되지 않은 서버)만 불러온 쪽 흐름에서 직접 계산한다. */
function FlowSankey({ chains, fallback, onNode }: { chains?: FlowChains; fallback?: FlowPage; onNode: (g: string, side: "from" | "to") => void }) {
  const [table, setTable] = useState(false);
  const links: SankeyLink[] = chains
    ? (chains.links ?? []).map((l) => ({ from: l.source, to: l.target, value: l.value, kind: l.kind ?? "normal", col: l.col === 1 ? 1 : 0 }))
    : flowLinks(fallback ?? { nodes: [], edges: [] });
  if (!links.length)
    return (
      <section aria-label="데이터 흐름 Sankey" className="my-4">
        <EmptyState title="이 조건의 흐름이 없습니다" desc="Source·Target·edge type 필터를 줄이거나 지워 보세요." />
      </section>
    );
  const total = chains ? chains.total_flows : (fallback?.summary.total_flows ?? 0);
  const loaded = chains ? chains.analyzed_flows : (fallback?.edges.length ?? 0);
  const partialRange = loaded < total;
  return (
    <section aria-label="데이터 흐름 Sankey" className="my-4 rounded-r10 border border-line bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-16 font-semibold">데이터는 변수에서 리소스를 거쳐 출력과 인스턴스로 흐릅니다</h2>
          <p className="mt-1 text-13 text-ink-3"><Term k="데이터 흐름">데이터 흐름</Term>: 출발 → 경유 엔티티 → 이어지는 도착 · 띠 굵기 = 연결 경로 수 · 노드를 누르면 흐름 목록 필터</p>
        </div>
        <Segmented value={table ? "table" : "chart"} onChange={(v) => setTable(v === "table")} label="Sankey 보기 방식" options={[{ value: "chart", label: "차트" }, { value: "table", label: "표로 보기" }]} />
      </div>
      <div className="mt-3"><ChartLegend items={[{ label: "일반 흐름", color: "#DDD8FF" }, { label: "데이터 소스 유입", color: "#F7DDC4" }, { label: "외부 불투명·해석 불가", color: "", hatch: true }]} /></div>
      <div className="mt-4 overflow-x-auto">
        {table ? (
          <table className="w-full text-13">
            <thead><tr><th className="py-2 text-left text-ink-3">구간</th><th className="text-left text-ink-3">출발</th><th className="text-left text-ink-3">도착</th><th className="text-right text-ink-3">흐름 수</th></tr></thead>
            <tbody>{links.sort((a, b) => b.value - a.value).map((l, i) => <tr key={i} className="border-t border-line"><td className="py-2 text-ink-3">{l.col === 1 ? "경유 → 도착" : "출발 → 경유"}</td><td className="font-mono text-12">{l.from}</td><td className="font-mono text-12">{l.to}</td><td className="text-right tabular-nums">{l.value}</td></tr>)}</tbody>
          </table>
        ) : (
          <div className="min-w-[640px]"><Sankey links={links} onNode={onNode} /></div>
        )}
      </div>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <Notice tone={partialRange ? "warning" : "info"} title={partialRange ? `집계 범위: 흐름 ${total}개 중 ${loaded}개만 반영됨` : `집계 범위: 흐름 ${total}개 전체`}>
            {chains ? "서버가 이 조건의 모든 흐름을 이어 붙인 값입니다. " : "서버 집계를 받지 못해 불러온 흐름으로만 계산했습니다. "}
            한 흐름의 도착 엔티티에서 다음 흐름이 출발하는 실제 2단계 연결(entity_address로 이음)만 경유로 셉니다. 이어지는 흐름이 없으면 "여기서 끝"입니다. 불투명(opaque)·해석 불가(resolved=false)는 빗금 구간으로 남깁니다.
          </Notice>
        </div>
      </div>
    </section>
  );
}
function SupplyOverview({ id }: { id: string }) {
  const r = useApi((s) => unwrap(api.GET("/api/scans/{scan_id}/dependencies", { signal: s, params: { path: path(id) } })), `supply:${id}`);
  if (!r.data) return r.error ? <State {...r} /> : null;
  const { modules, providers } = r.data;
  const mPin = modules.filter((m) => m.immutable).length;
  const pPin = providers.filter((p) => p.version_pinned).length;
  const card = (title: string, sub: string, total: number, pinned: number, unit: string) => (
    <section className="rounded-r10 border border-line bg-surface p-4">
      <h2 className="text-16 font-semibold">{title}</h2>
      <p className="mb-3 mt-1 text-13 text-ink-3">{sub}</p>
      <ChartLegend items={[{ label: `고정 ${pinned}`, color: "#059669" }, { label: `미고정 ${total - pinned}`, color: "#EA580C" }]} />
      <div className="mt-4"><Donut data={[{ key: "p", value: pinned, color: "#059669" }, { key: "u", value: total - pinned, color: "#EA580C" }]} value={total} label={unit} /></div>
    </section>
  );
  const rows = [
    ...modules.map((m) => ({ kind: "모듈", name: m.address, source: m.source || "-", ver: m.source_type === "LOCAL" ? "로컬" : m.version || m.ref || "-", pinned: m.immutable })),
    ...providers.map((p) => ({ kind: "provider", name: p.name || p.address, source: p.source || "-", ver: p.version || "-", pinned: p.version_pinned })),
  ];
  return (
    <div className="my-4 space-y-4">
      <div className="grid gap-4 lg:grid-cols-2">
        {card(modules.length ? `외부 모듈 ${modules.length}개 중 ${modules.length - mPin}개가 버전에 고정되지 않았습니다` : "외부 모듈 선언이 없습니다", "외부 모듈 버전 고정 여부", modules.length, mPin, "모듈")}
        {card(providers.length ? `Provider ${providers.length}개 중 ${providers.length - pPin}개만 고정되지 않았습니다` : "Provider 선언이 없습니다", "Provider 버전 고정 여부", providers.length, pPin, "provider")}
      </div>
      <section aria-label="버전 고정 현황" className="overflow-x-auto rounded-r10 border border-line bg-surface">
        <table className="w-full text-13">
          <thead><tr>{["종류", "이름", "소스", "버전·ref", "고정 여부"].map((h) => <th key={h} className="whitespace-nowrap bg-canvas px-4 py-3 text-left font-semibold text-ink-3">{h}</th>)}</tr></thead>
          <tbody>
            {rows.map((x) => (
              <tr key={x.kind + x.name} className="border-t border-line">
                <td className="px-4 py-3 text-ink-2">{x.kind}</td>
                <td className="px-4 py-3 font-mono text-12">{x.name}</td>
                <td className="px-4 py-3 font-mono text-12 text-ink-2">{x.source}</td>
                <td className="px-4 py-3 font-mono text-12">{x.ver}</td>
                <td className="px-4 py-3"><span className={`inline-flex h-6 items-center gap-1 rounded-full px-2 text-12 font-semibold ${x.pinned ? "bg-ok-bg text-ok-fg" : "bg-sev-high-bg text-sev-high-fg"}`}>{x.pinned ? <Lock size={12} aria-hidden /> : <LockOpen size={12} aria-hidden />}{x.pinned ? "고정" : "미고정"}</span></td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={5} className="px-4 py-6 text-center text-ink-3">선언이 없습니다.</td></tr>}
          </tbody>
        </table>
      </section>
    </div>
  );
}
export { SupplyOverview };
export function FlowsTab({
  id,
  partial = false,
}: {
  id: string;
  partial?: boolean;
}) {
  const [view, setView] = useState<"browse" | "trace">("browse");
  const [all, setAll] = useState(false);
  const [list, setList] = useState(false);
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [groupNote, setGroupNote] = useState("");
  const [type, setType] = useState("");
  const [offset, setOffset] = useState(0);
  const [entity, setEntity] = useState("");
  const r = useApi(
    async (s) => {
      const load = (pageOffset: number, limit: number) =>
        unwrap(
          api.GET("/api/scans/{scan_id}/flows", {
            signal: s,
            params: {
              path: path(id),
              query: {
                source: source || undefined,
                target: target || undefined,
                edge_type: type || undefined,
                limit,
                offset: pageOffset,
              },
            },
          }),
        );
      return all && !list
        ? collectFlowPages((o) => load(o, 50))
        : { ...(await load(offset, 20)), complete: true };
    },
    JSON.stringify([id, source, target, type, offset, all, list]),
  );
  // 띠(Sankey)는 같은 조건의 모든 흐름을 서버가 이어 붙여 준다. 페이지를 모두 받아 합산하지 않는다.
  const chains = useApi(
    (s) =>
      unwrap(
        api.GET("/api/scans/{scan_id}/flow-summary", {
          signal: s,
          params: { path: path(id), query: { source: source || undefined, target: target || undefined, edge_type: type || undefined } },
        }),
      ),
    JSON.stringify(["chains", id, source, target, type]),
  );
  return (
    <>
      {partial && (
        <p
          role="status"
          className="my-4 rounded-r10 bg-sev-medium-bg p-3 text-14 text-sev-medium-fg"
        >
          부분 분석 결과입니다. 그래프는 분석 엔진이 반환한 흐름만 표시하며,
          분석되지 않은 동적 흐름은 포함하지 않습니다. 요약의 진단에서 분석
          제한을 확인하세요.
        </p>
      )}
      {r.data && (
        <div className="my-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <StatTile label="전체 흐름" value={r.data.summary.total_flows ?? 0} sub="분석된 데이터 흐름 전체" />
          <StatTile label="모듈 간 흐름" value={r.data.summary.cross_module_flows ?? 0} sub="모듈 경계를 넘는 흐름" />
          <StatTile label="해석 불가" value={r.data.summary.unresolved_flows ?? 0} sub="대상을 확인하지 못한 흐름" />
          <StatTile label="외부 불투명" value={r.data.summary.opaque_external_flows ?? 0} sub="외부 모듈 안에서 불투명한 흐름" />
        </div>
      )}
      <div
        className="my-4 inline-flex gap-1 rounded-r6 bg-line p-1"
        role="group"
        aria-label="데이터 흐름 보기"
      >
        {([["browse", "흐름 탐색"], ["trace", "경로 추적"]] as const).map(([k, label]) => (
          <button
            key={k}
            className={`h-ctl-sm whitespace-nowrap rounded-r6 px-3 text-13 ${view === k ? "bg-surface font-semibold text-brand-text shadow-sm" : "text-ink-2"}`}
            aria-pressed={view === k}
            onClick={() => setView(k)}
          >
            {label}
          </button>
        ))}
      </div>
      {view === "browse" ? (
        <>
          {!list && (
            <>
            {!chains.data && !(chains.error && r.data) ? (
              chains.error ? <State {...chains} /> : <ChartLoading />
            ) : (
              <FlowSankey
                chains={chains.data}
                fallback={r.data}
                onNode={(g, side) => {
                  // 서버의 Source·Target 필터는 정확히 같은 주소만 거른다. 묶음에 주소가 하나일 때만 걸고, 여럿이면 안내만 한다.
                  const group = chains.data?.groups?.find((x) => x.label === g);
                  const known = group ? group.address_count : [...new Set((r.data?.nodes ?? []).filter((n) => groupOf(n.address) === g).map((n) => n.address))].length;
                  const only = group ? group.addresses?.[0] : (r.data?.nodes ?? []).find((n) => groupOf(n.address) === g)?.address;
                  if (known === 1 && only) {
                    setSource(side === "from" ? only : "");
                    setTarget(side === "to" ? only : "");
                    setGroupNote("");
                  } else {
                    setGroupNote(known > 1 ? `${g}에는 주소 ${known}개가 묶여 있어 하나의 필터로 걸 수 없습니다. Source·Target 검색에 주소를 입력하세요.` : "");
                  }
                  setOffset(0);
                }}
              />
            )}
            {groupNote && <p role="status" className="my-2 text-13 text-ink-3">{groupNote}</p>}
            </>
          )}
          <Panel title="Data Flow">
            {!list && (
              <div
                className="mb-3 flex gap-3"
                role="group"
                aria-label="흐름 표시 범위"
              >
                <button
                  className="rounded border px-3 py-2"
                  aria-pressed={!all}
                  onClick={() => setAll(false)}
                >
                  페이지별 보기
                </button>
                <button
                  className="rounded border px-3 py-2"
                  aria-pressed={all}
                  onClick={() => setAll(true)}
                >
                  전체 연결 불러오기
                </button>
              </div>
            )}
            <div className="grid gap-3 md:grid-cols-3">
              <input
                aria-label="Flow source"
                placeholder="Source 검색"
                className="input"
                value={source}
                onChange={(e) => {
                  setSource(e.target.value);
                  setOffset(0);
                }}
              />
              <input
                aria-label="Flow target"
                placeholder="Target 검색"
                className="input"
                value={target}
                onChange={(e) => {
                  setTarget(e.target.value);
                  setOffset(0);
                }}
              />
              <select
                aria-label="Flow type"
                className="input"
                value={type}
                onChange={(e) => {
                  setType(e.target.value);
                  setOffset(0);
                }}
              >
                {[
                  "",
                  "PASSES_TO_MODULE_INPUT",
                  "RETURNS_FROM_MODULE_OUTPUT",
                  "PROPAGATES_THROUGH_LOCAL",
                  "SINKS_TO_RESOURCE_ATTRIBUTE",
                  "PASSES_TO_OUTPUT",
                  "FLOWS_TO",
                ].map((t) => (
                  <option key={t} value={t}>
                    {t || "전체 edge type"}
                  </option>
                ))}
              </select>
            </div>
            {!r.data ? (
              <State {...r} />
            ) : (
              <>
                <p className="my-4 text-sm">
                  전체 일치 흐름 {r.data.summary.total_flows ?? 0}개 ·{" "}
                  {all && !list
                    ? `불러온 연결 ${r.data.edges.length}개`
                    : `현재 페이지 ${r.data.edges.length ? offset + 1 : 0}–${offset + r.data.edges.length}번 표시 (페이지당 20개)`}
                </p>
                {!r.data.complete && (
                  <p role="status">
                    전체 흐름을 모두 불러오지 못했습니다. 표시 범위는 불러온
                    연결에 한정됩니다. 필터로 범위를 좁혀 주세요.
                  </p>
                )}
                <label>
                  <input
                    type="checkbox"
                    checked={list}
                    onChange={(e) => setList(e.target.checked)}
                  />
                  목록 보기
                </label>
                {(!all || list) && (
                  <p className="my-2 text-xs text-ink-3">
                    다른 페이지의 연결은 이 그래프에 포함되지 않습니다. 노드를
                    선택하고 인접 흐름을 열면 해당 주소의 연결을 확인할 수
                    있습니다.
                  </p>
                )}
                {!list && (
                  <FlowGraph
                    nodes={r.data.nodes}
                    edges={r.data.edges}
                    onCenter={setEntity}
                  />
                )}
                {list &&
                  r.data.edges.map((e) => (
                    <article
                      key={e.id}
                      className="my-3 rounded border border-line p-3"
                    >
                      <button
                        className="break-all text-left font-mono text-brand-text"
                        onClick={() => setEntity(e.source)}
                      >
                        {e.source}
                      </button>
                      <p className="my-2 text-xs text-ink-3">↓ {e.type}</p>
                      <button
                        className="break-all text-left font-mono text-brand-text"
                        onClick={() => setEntity(e.target)}
                      >
                        {e.target}
                      </button>
                      <p className="mt-3 text-xs">
                        {[
                          "source_category",
                          "sink_category",
                          "resolved",
                          "opaque",
                          "external",
                        ]
                          .map((k) => `${k}: ${e.metadata?.[k] ?? "-"}`)
                          .join(" · ")}
                      </p>
                    </article>
                  ))}
                {!r.data.edges.length && <p>일치하는 흐름이 없습니다.</p>}
                {(!all || list) && (
                  <Pager
                    offset={offset}
                    count={r.data.edges.length}
                    setOffset={setOffset}
                  />
                )}
              </>
            )}
          </Panel>
          {entity && <EntityFlow id={id} address={entity} />}
        </>
      ) : (
        <TraceForm id={id} />
      )}
    </>
  );
}
function EntityFlow({ id, address }: { id: string; address: string }) {
  const region = useRef<HTMLDivElement>(null);
  useEffect(() => {
    region.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [address]);
  const [list, setList] = useState(false);
  const r = useApi(
    (s) =>
      unwrap(
        api.GET("/api/scans/{scan_id}/flows/{entity_address}", {
          signal: s,
          params: { path: { scan_id: id, entity_address: address } },
        }),
      ),
    `${id}:${address}`,
  );
  return (
    <div ref={region} className="scroll-mt-20">
      <Panel title={`인접 흐름: ${address}`}>
        {!r.data ? (
          <State {...r} />
        ) : (
          <>
            <label>
              <input
                type="checkbox"
                checked={list}
                onChange={(e) => setList(e.target.checked)}
              />
              목록 보기
            </label>
            {!list && (
              <FlowGraph
                nodes={r.data.nodes ?? []}
                edges={[
                  ...new Map(
                    [...r.data.upstream, ...r.data.downstream].map((e) => [
                      e.id,
                      e,
                    ]),
                  ).values(),
                ]}
                label="인접 흐름 그래프"
              />
            )}
            {list &&
              (["upstream", "downstream"] as const).map((k) => (
                <div key={k}>
                  <h3 className="my-3">{k}</h3>
                  {r.data![k].map((e) => (
                    <p key={e.id} className="my-2 break-all font-mono text-xs">
                      {e.source} → {e.target}
                    </p>
                  ))}
                  {!r.data![k].length && <p>없음</p>}
                </div>
              ))}
            {r.data.truncated && <p>일부 흐름만 표시됩니다.</p>}
          </>
        )}
      </Panel>
    </div>
  );
}
