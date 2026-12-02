"use client";
import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ChevronRight, CircleAlert, CircleHelp, Code2, FlaskConical, Lock, ShieldAlert, Upload } from "lucide-react";
import { api, unwrap } from "@/api/client";
import { explainScanError } from "@/api/errors";
import type { components } from "@/api/generated/schema";
import { useApi } from "@/api/hooks";
import { resolveTab, tabQuery, type Group, type View } from "@/lib/module-tabs";
import { cn } from "@/lib/utils";
import { ExampleNote, State, Time, shortUrl } from "./live-shared";
import { ForkButton, StarButton } from "./module-actions";
import { IntegrityBadge, IntegrityChip, ModuleIntegrity } from "./module-integrity";
import { ModuleSettings } from "./module-settings";
import { ModuleSummary } from "./module-summary";
import { ModuleUse } from "./module-use";
import { ReputationEvidence } from "./reputation-evidence";
import { SecurityBadge } from "./security-badge";
import { TrustExplorer } from "./trust-explorer";
import { Alert } from "./ui/alert";
import { buttonVariants } from "./ui/button";
import { Card, StatTile } from "./ui/card";
import { SeverityDonut, SeverityStackBar, sevColors, sevLabels, type Counts } from "./ui/charts";
import { Drawer } from "./ui/drawer";
import { Segmented } from "./ui/segmented";
import { EmptyState } from "./ui/states";

type Detail = components["schemas"]["RepositoryDetail"];
type Version = components["schemas"]["VersionDetail"];
type Variable = {
  name: string;
  type?: string | null;
  default?: string | null;
  required?: boolean;
  description?: string | null;
  sensitive?: boolean;
};
const groups: [Group, string][] = [
  ["overview", "개요"],
  ["use", "사용하기"],
  ["security", "보안"],
  ["versions", "버전·출처"],
  ["settings", "설정"],
];
const subViews: Partial<Record<Group, [View, string][]>> = {
  use: [["use", "사용하기"], ["io", "입력·출력"]],
  versions: [["list", "버전"], ["trust", "신뢰·비교"], ["reputation", "평판 근거"]],
};
const scannerNames: Record<string, string> = {
  checkov: "보안 설정 (Checkov)",
  source_trust: "공급망 신뢰",
  correlation: "상관 분석",
};
const counts = (s: components["schemas"]["FindingSummary"]): Counts => ({
  critical: s.critical, high: s.high, medium: s.medium, low: s.low, info: s.info, unknown: s.unknown,
});
const th = "whitespace-nowrap bg-canvas px-4 py-3 text-left text-13 font-semibold text-ink-3";
const td = "border-t border-line px-4 py-3 align-top text-13";

const typeHead = (t?: string | null) => (t || "any").trim().split(/[(\s]/)[0] || "any";
function Interface({ version, useHref }: { version: Version; useHref: string }) {
  const variables = version.variables as Variable[] | null;
  const outputs = version.outputs as Variable[] | null;
  const [tab, setTab] = useState<"in" | "out">("in");
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<"" | "required" | "optional">("");
  if (variables == null || outputs == null)
    return <EmptyState title="이 버전에서는 입력·출력 정보를 읽지 못했습니다." />;
  const required = variables.filter((v) => v.required).length;
  const types = [...variables.reduce((m, v) => m.set(typeHead(v.type), (m.get(typeHead(v.type)) ?? 0) + 1), new Map<string, number>())].sort((a, b) => b[1] - a[1]);
  const typeMax = Math.max(1, ...types.map(([, n]) => n));
  const match = (x: Variable) => !q || `${x.name} ${x.description ?? ""}`.toLowerCase().includes(q.toLowerCase());
  const ins = variables.filter((v) => match(v) && (!mode || (mode === "required" ? v.required : !v.required)));
  const outs = outputs.filter(match);
  const field = "h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14";
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-24 font-bold">입력·출력</h2>
          <p className="mt-1 text-14 text-ink-2">이 모듈이 받는 변수와 내보내는 값을 검색하고 비교합니다.</p>
        </div>
        <Link href={useHref} className={buttonVariants()}><Code2 aria-hidden /> 사용하기로 이동</Link>
      </div>
      <Segmented
        label="입력·출력"
        value={tab}
        onChange={(v) => { setTab(v); setQ(""); setMode(""); }}
        options={[{ value: "in", label: `입력 ${variables.length}` }, { value: "out", label: `출력 ${outputs.length}` }]}
      />
      {tab === "in" && variables.length > 0 && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title={`입력 ${variables.length}개 중 필수는 ${required}개입니다`} desc="필수/선택 비율">
            <ul className="mb-2 flex gap-4 text-13 text-ink-2">
              <li className="flex items-center gap-1.5"><i className="h-3 w-3 rounded-sm bg-brand" />필수 <b className="tabular-nums">{required}</b></li>
              <li className="flex items-center gap-1.5"><i className="h-3 w-3 rounded-sm bg-line-strong" />선택 <b className="tabular-nums">{variables.length - required}</b></li>
            </ul>
            <div role="img" aria-label={`필수 ${required}, 선택 ${variables.length - required}`} className="flex h-3 overflow-hidden rounded-full bg-line-strong">
              <i className="block bg-brand" style={{ width: `${(required / variables.length) * 100}%` }} />
            </div>
            <p className="mt-2 text-13 text-ink-3">필수 입력 {((required / variables.length) * 100).toFixed(1)}%</p>
          </Card>
          <Card title="변수 타입 분포" desc="타입 첫 단어 기준 · 클라이언트 집계">
            <ul className="space-y-2">
              {types.slice(0, 6).map(([t, n]) => (
                <li key={t} className="grid grid-cols-[5rem_minmax(0,1fr)_2.5rem] items-center gap-3 text-13">
                  <code className="text-12">{t}</code>
                  <span className="h-2.5 overflow-hidden rounded-full bg-line"><i className="block h-full rounded-full bg-brand" style={{ width: `${(n / typeMax) * 100}%` }} /></span>
                  <b className="text-right tabular-nums">{n}</b>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      )}
      <div className="rounded-r10 border border-line bg-surface">
        <div className="flex flex-wrap items-center gap-2 p-3">
          <input aria-label="변수·출력 검색" placeholder="검색어를 입력하세요" value={q} onChange={(e) => setQ(e.target.value)} className={`${field} min-w-0 flex-[1_1_12rem]`} />
          {tab === "in" && (
            <select aria-label="필수 여부" value={mode} onChange={(e) => setMode(e.target.value as typeof mode)} className={field}>
              <option value="">전체</option>
              <option value="required">필수</option>
              <option value="optional">선택</option>
            </select>
          )}
          <span className="ml-auto text-13 text-ink-3">{tab === "in" ? `${variables.length}개 중 ${ins.length}개` : `${outputs.length}개 중 ${outs.length}개`}</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse">
            <thead><tr>{(tab === "in" ? ["이름", "타입", "기본값", "설명"] : ["이름", "설명"]).map((x) => <th key={x} className={th}>{x}</th>)}</tr></thead>
            <tbody>
              {tab === "in"
                ? ins.map((v) => (
                    <tr key={v.name}>
                      <td className={td}>
                        <code className="text-13">{v.name}</code>
                        {v.required && <span className="ml-2 inline-flex h-6 items-center rounded-full bg-brand-soft px-2 text-12 font-semibold text-brand-text">필수</span>}
                      </td>
                      <td className={td}><code className="block max-w-56 truncate text-12" title={v.type || undefined}>{v.type || "—"}</code></td>
                      <td className={td}><code className="block max-w-48 truncate text-12" title={v.default || undefined}>{v.required ? "—" : (v.default ?? "—")}</code></td>
                      <td className={`${td} min-w-64 text-ink-2`}>{v.description}</td>
                    </tr>
                  ))
                : outs.map((o) => (
                    <tr key={o.name}>
                      <td className={td}><code className="text-13">{o.name}</code></td>
                      <td className={`${td} text-ink-2`}>{o.description}</td>
                    </tr>
                  ))}
            </tbody>
          </table>
        </div>
        {(tab === "in" ? !ins.length : !outs.length) && (
          <div className="p-4">
            <EmptyState title={q || mode ? "일치하는 항목이 없습니다" : tab === "in" ? "입력 변수가 없습니다." : "출력이 없습니다."} desc={q || mode ? "검색어를 줄이거나 필터를 해제해 보세요." : undefined} />
          </div>
        )}
      </div>
    </div>
  );
}

function Security({ base, version }: { base: string; version: Version }) {
  const scan = version.scan;
  if (!scan)
    return (
      <div className="space-y-4">
        <SecurityBadge criticalRules={version.critical_rules} highRules={version.high_rules} />
        <EmptyState title="아직 검사 결과가 없습니다." desc="검사가 끝나면 위험도 분포가 표시됩니다." />
      </div>
    );
  const s = scan.summary;
  const example = scan.scope_summary?.example;
  const tools = Object.entries(version.scanner_breakdown ?? {});
  const toolMax = Math.max(1, ...tools.map(([, n]) => n));
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-24 font-bold">보안</h2>
          <p className="mt-1 text-14 text-ink-2">본체 탐지를 한눈에 보고, 규칙·파일 근거는 검사 상세에서 탐색합니다.</p>
        </div>
        <Link href={`${base}/scans/${scan.id}`} className={`${buttonVariants()} max-sm:w-full`}>검사 상세 열기</Link>
      </div>
      <SecurityBadge
        criticalRules={version.critical_rules}
        highRules={version.high_rules}
        unknown={s.unknown}
        scanStatus={scan.status}
        partialResult={scan.partial_result}
        scanHref={`${base}/scans/${scan.id}`}
        version={version.version}
        scannedAt={scan.finished_at || scan.created_at}
      />
      {scan.partial_result && (
        <Alert tone="warning" title="부분 분석 — 탐지 건수는 분석된 범위만 반영합니다">
          탐지 0건이어도 미분석 구간의 안전을 뜻하지 않습니다. 분석 범위와 누락 원인은 검사 상세 요약에서 확인할 수 있습니다.
        </Alert>
      )}
      <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
        <StatTile icon={<ShieldAlert size={16} aria-hidden />} label="본체 탐지" value={s.total} sub="탐지 건수 (규칙 종류 수와 다름)" />
        <StatTile icon={<CircleAlert size={16} aria-hidden />} label="Critical" value={s.critical} sub="즉시 확인 필요" />
        <StatTile icon={<CircleHelp size={16} aria-hidden />} label="미분류" value={s.unknown} sub="검사 도구가 심각도를 주지 않음" />
        <StatTile icon={<FlaskConical size={16} aria-hidden />} label="예제에서 별도" value={example?.total ?? 0} sub="배지·위 숫자에 포함 안 됨" />
      </div>
      <Card
        title={<>위험도 분포 <span className="ml-1 text-13 font-normal tabular-nums text-ink-3">탐지 {s.total}</span></>}
        desc={`Critical ${s.critical}건과 High ${s.high}건이 본체에서 탐지됐습니다 · 미분류는 비율 계산에서 빠지지 않고 빗금 구간으로 따로 표시합니다`}
      >
        <div className="max-sm:hidden"><SeverityDonut counts={counts(s)} total={s.total} /></div>
        <SeverityStackBar counts={counts(s)} className="mt-4 max-sm:mt-0" />
        {/* 모바일(bRQ0H 시트): 도넛 대신 누적 막대 한 줄 + 줄바꿈되는 범례 */}
        <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-13 sm:hidden" aria-label="심각도 범례">
          {(Object.keys(sevColors) as (keyof typeof sevColors)[]).map((k) => (
            <li key={k} className="inline-flex items-center gap-1.5"><i className="size-2.5 rounded-sm" style={{ background: sevColors[k] }} aria-hidden />{sevLabels[k]} <strong className="tabular-nums">{counts(s)[k]}</strong></li>
          ))}
        </ul>
        <ExampleNote summary={scan.scope_summary} />
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="검사 도구별" desc="검사 도구별 탐지 수 (scanner_breakdown)">
          {tools.length ? (
            <ul className="space-y-3">
              {tools.map(([k, n]) => (
                <li key={k} className="grid grid-cols-[8rem_minmax(0,1fr)_2.5rem] items-center gap-3 text-13">
                  <span className="font-mono text-ink-2">{scannerNames[k] || k}</span>
                  <span className="h-2.5 overflow-hidden rounded-full bg-line"><i className="block h-full rounded-full bg-brand" style={{ width: `${(n / toolMax) * 100}%` }} /></span>
                  <strong className="text-right tabular-nums">{n}</strong>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-13 text-ink-3">검사 도구별 집계가 없습니다.</p>
          )}
        </Card>
        <Card title="예제·테스트 탐지 (본체와 분리)" desc="examples/ · tests/ 아래에서 나온 탐지입니다">
          {example?.total ? (
            <>
              <SeverityStackBar counts={{ critical: example.critical, high: example.high, medium: example.medium, low: 0, info: 0, unknown: 0 }} />
              <p className="mt-3 text-13 text-ink-2">Critical {example.critical} · High {example.high} · Medium {example.medium}</p>
              <Link href={`${base}/scans/${scan.id}`} className="mt-2 inline-block text-13 font-semibold text-brand-text hover:underline">예제 탐지 보기 →</Link>
            </>
          ) : (
            <p className="text-13 text-ink-3">예제·테스트에서 나온 탐지가 없습니다.</p>
          )}
        </Card>
      </div>
      <Link href={`${base}/scans/${scan.id}`} className="inline-block text-14 font-semibold text-brand-text hover:underline">상세 보기 →</Link>
    </div>
  );
}

function Versions({ base, detail }: { base: string; detail: Detail }) {
  const [table, setTable] = useState(false);
  const max = Math.max(1, ...detail.versions.map((v) => v.scan?.summary.total ?? 0));
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-24 font-bold">버전·출처</h2>
          <p className="mt-1 text-14 text-ink-2">버전별 탐지 추이와 출처 근거를 확인하고 두 버전을 비교합니다.</p>
        </div>
        <Link href={`${base}?${tabQuery("versions", "trust")}`} className={buttonVariants()}>두 버전 비교</Link>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
      <Segmented label="버전 보기 방식" value={table ? "table" : "chart"} onChange={(v) => setTable(v === "table")} options={[{ value: "chart", label: "차트" }, { value: "table", label: "표로 보기" }]} />
      </div>
      {detail.versions.length === 1 && (
        <EmptyState title="큰 차트 대신 요약을 보여 줍니다" desc="버전이 1개뿐입니다. 버전이 하나 더 등록되면 추이가 나타납니다." />
      )}
      <div role="group" aria-label="심각도 범례" className="flex flex-wrap gap-4 text-13 text-ink-2">
        {["Critical", "High", "Medium", "Low", "Info", "미분류"].map((l, i) => (
          <span key={l} className="flex items-center gap-1.5"><i className={`h-3 w-3 rounded-sm ${i === 5 ? "hatch" : ""}`} style={i === 5 ? undefined : { background: ["#DC2626", "#EA580C", "#D97706", "#2563EB", "#64748B"][i] }} />{l}</span>
        ))}
      </div>
    {table ? (
      <div className="overflow-x-auto rounded-r10 border border-line bg-surface">
        <table className="w-full text-13" aria-label="버전별 탐지 표">
          <thead><tr>{["버전", "등록", "Critical", "High", "Medium", "Low", "Info", "미분류", "무결성"].map((h) => <th key={h} className="whitespace-nowrap bg-canvas px-4 py-3 text-left font-semibold text-ink-3">{h}</th>)}</tr></thead>
          <tbody>
            {detail.versions.map((v, i) => {
              const c = v.scan?.summary;
              return (
                <tr key={`${v.version}:${i}`} className="border-t border-line">
                  <td className="px-4 py-3 font-semibold">{v.version}</td>
                  <td className="px-4 py-3"><Time value={v.created_at} /></td>
                  {[c?.critical, c?.high, c?.medium, c?.low, c?.info, c?.unknown].map((n, k) => <td key={k} className="px-4 py-3 tabular-nums">{n ?? "—"}</td>)}
                  <td className="px-4 py-3"><IntegrityBadge info={v.integrity} /></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    ) : (
    <ul className="divide-y divide-line overflow-hidden rounded-r10 border border-line bg-surface">
      {detail.versions.map((v, i) => (
        <li key={`${v.version}:${i}`} className="flex flex-wrap items-center gap-3 px-4 py-3">
          {v.state === "STORED" ? (
            <Link href={`${base}?version=${v.version}`} className="w-16 text-14 font-semibold text-brand-text hover:underline">{v.version}</Link>
          ) : (
            <span className="w-16 text-14 font-semibold text-ink-3">{v.version}</span>
          )}
          {v.version === detail.latest_version && (
            <span className="inline-flex h-6 items-center rounded-full border border-line-strong px-2 text-12 font-semibold text-ink-2">최신</span>
          )}
          <span className="min-w-0 flex-1 text-13 text-ink-3">
            <Time value={v.created_at} />
            {v.commit_hash && ` · ${v.commit_hash.slice(0, 7)}`}
            {v.state === "FAILED" && ` · ${v.failure ? explainScanError(v.failure) : "검사 실패"}`}
          </span>
          {v.scan && <SeverityStackBar counts={counts(v.scan.summary)} max={max} className="hidden w-40 sm:block" />}
          <IntegrityBadge info={v.integrity} />
          {v.state === "STORED" && v.scan && <span className="text-13 text-ink-3">탐지 <span className="tabular-nums">{v.scan.summary.total}</span></span>}
          <SecurityBadge
            criticalRules={v.critical_rules}
            highRules={v.high_rules}
            unknown={v.state === "STORED" ? v.scan?.summary.unknown : undefined}
            scanStatus={v.scan?.status}
            partialResult={v.scan?.partial_result}
            scanHref={v.scan ? `${base}/scans/${v.scan.id}` : null}
          />
          {v.scan && v.state !== "STORED" && <Link className="text-13 font-semibold text-brand-text" href={`${base}/scans/${v.scan.id}`}>검사 보기</Link>}
        </li>
      ))}
    </ul>
    )}
      <p className="text-13 text-ink-3">등록 실패·검사 중 버전도 숨기지 않고 목록에 표시합니다. 막대는 각 버전의 본체 탐지 기준입니다.</p>
    </div>
  );
}

export function ModulePage({ owner, name }: { owner: string; name: string }) {
  const query = useSearchParams();
  const requested = query.get("version") || undefined;
  const [drawer, setDrawer] = useState(false);
  const r = useApi(
    (s) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}", {
          signal: s,
          params: { path: { owner, name }, query: { version: requested } },
        }),
      ),
    `repository:${owner}/${name}:${requested}`,
  );
  if (!r.data)
    return (
      <State
        error={
          r.error && /not found/i.test(r.error)
            ? "모듈을 찾을 수 없습니다. 비공개이거나 없는 모듈입니다."
            : r.error
        }
        retry={r.retry}
      />
    );
  const d = r.data;
  const v = d.version;
  const resolved = resolveTab(query.get("tab"), query.get("view"));
  // 설정 탭은 주인에게만 있다. 남이 ?tab=settings로 와도 개요를 본다.
  const shown = groups.filter(([key]) => key !== "settings" || d.is_owner);
  const group = shown.some(([key]) => key === resolved.group) ? resolved.group : "overview";
  const view = group === resolved.group ? resolved.view : "";
  const base = `/@${d.owner}/${d.name}`;
  const href = (g: Group, w: View = "") => {
    const q = tabQuery(g, w, requested);
    return q ? `${base}?${q}` : base;
  };
  const origin = d.origin_url && /^https?:\/\//i.test(d.origin_url) ? d.origin_url : null;
  const count: Partial<Record<Group, number>> = {
    security: v?.scan?.summary.total,
    versions: d.versions.length,
  };
  const trailing = "text-13 text-ink-3";
  // 디자인(aX10M): 모바일 사용하기 탭은 입력에 집중하도록 머리의 버튼·메타를 접는다.
  // 탭 이동과 무결성 확인(사용하기 패널의 다운로드 검증 Alert)은 남긴다.
  const focusUse = group === "use" || group === "security" ? "max-sm:hidden" : "";
  // 무결성 칩은 보안 탭의 유일한 무결성 진입점이라 모바일에서도 남긴다(사용하기 탭은 다운로드 검증 Alert에서 연다).
  const focusMeta = group === "use" ? "max-sm:hidden" : "";
  return (
    <div className="page-enter">
      <nav aria-label="경로" className="mb-4 flex items-center gap-2 text-13 text-ink-3 max-sm:hidden">
        <Link href="/explore" className="hover:text-navy">탐색</Link>
        <ChevronRight size={14} aria-hidden />
        <Link href={`/@${d.owner}`} className="hover:text-navy">@{d.owner}</Link>
        <ChevronRight size={14} aria-hidden />
        <span aria-current="page" className="font-semibold text-ink">{d.name}</span>
      </nav>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="break-all text-24 font-bold sm:text-32">
              <Link className="font-normal text-ink-3 hover:text-brand-text" href={`/@${d.owner}`}>@{d.owner}</Link>
              <span className="font-normal text-ink-3"> / </span>
              {d.name}
            </h1>
            {v && (
              <SecurityBadge
                criticalRules={v.critical_rules}
                highRules={v.high_rules}
                unknown={v.scan?.summary.unknown}
                scanStatus={v.scan?.status}
                partialResult={v.scan?.partial_result}
                scanHref={v.scan ? `${base}/scans/${v.scan.id}` : null}
                version={v.version}
                scannedAt={v.scan?.finished_at || v.scan?.created_at}
                showScan={false}
              />
            )}
          </div>
          {d.description && <p className="mt-2 max-w-3xl text-14 text-ink-2">{d.description}</p>}
        </div>
        <div className={`flex w-full flex-wrap items-center gap-2 sm:w-auto ${focusUse}`}>
          {v?.state === "STORED" && (
            <Link href={href("use")} className={`${buttonVariants()} max-sm:w-full`}>
              <Code2 aria-hidden /> 사용하기
            </Link>
          )}
          <StarButton key={`star:${d.owner}/${d.name}`} detail={d} />
          <ForkButton key={`fork:${d.owner}/${d.name}`} detail={d} />
          {d.is_owner && (
            <Link href={`/new?repository=${encodeURIComponent(d.name)}`} className={buttonVariants({ variant: "secondary" })}>
              <Upload aria-hidden />새 버전 올리기
            </Link>
          )}
        </div>
      </div>
      <div className={`mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-13 text-ink-3 ${focusMeta}`}>
        {v && <IntegrityChip info={v.integrity} fileCount={v.file_count} onClick={() => setDrawer(true)} />}
        {v && (
          <span className="inline-flex h-ctl-sm items-center rounded-full border border-brand px-3 font-semibold text-brand-text">
            {v.version}{v.version === d.latest_version ? " · 최신" : ""}
          </span>
        )}
        {v?.scan && (
          <span>
            검사: {v.version} · <Time value={v.scan.finished_at || v.scan.created_at} />
          </span>
        )}
        {d.visibility === "PRIVATE" && (
          <span className="inline-flex items-center gap-1"><Lock size={14} />비공개</span>
        )}
        {v?.license && <span>{v.license}</span>}
        {d.provider && <span>{d.provider}</span>}
        {d.origin_type === "FORK" &&
          (d.forked_from ? (
            <span>
              원본:{" "}
              <Link className="text-brand-text hover:underline" href={`/@${d.forked_from.owner}/${d.forked_from.name}`}>
                @{d.forked_from.owner}/{d.forked_from.name}
              </Link>
            </span>
          ) : (
            <span>다른 모듈에서 가져옴</span>
          ))}
        {origin && d.origin_type !== "FORK" && (
          <span>
            {/* 미러: 서비스가 원본 저장소를 그대로 옮겨 둔 것. */}
            {d.mirror && (
              <span className="mr-1.5 rounded-r6 bg-sev-info-bg px-1.5 py-0.5 font-semibold text-sev-info-fg">미러</span>
            )}
            {d.mirror ? "· " : ""}원본:{" "}
            <a className="text-brand-text hover:underline" href={origin} target="_blank" rel="noopener noreferrer nofollow">
              {shortUrl(origin)}
            </a>
            {v?.source_ref && <span> @ {v.source_ref}</span>}
          </span>
        )}
      </div>
      {v && v.state !== "STORED" && (
        <Alert className="mt-5" tone={v.state === "FAILED" ? "danger" : "warning"}
          title={v.state === "FAILED" ? "검사에 실패해 등록되지 않았습니다." : "검사가 진행 중입니다. 끝나면 등록됩니다."}
          action={v.scan ? <Link className="text-13 font-semibold underline" href={`${base}/scans/${v.scan.id}`}>검사 보기</Link> : undefined}>
          {v.state === "FAILED" && v.failure ? explainScanError(v.failure) : null}
        </Alert>
      )}
      {v && d.latest_version && v.version !== d.latest_version && (
        <Alert className="mt-5" tone="info" title={`${v.version}을 보고 있습니다.`}
          action={<Link className="text-13 font-semibold underline" href={base}>최신 버전({d.latest_version}) 보기</Link>} />
      )}
      <nav className="mb-6 mt-6 flex gap-1 overflow-x-auto border-b border-line" aria-label="모듈 탭">
        {shown.map(([key, label]) => (
          <Link
            key={key}
            href={href(key)}
            scroll={false}
            aria-current={group === key ? "page" : undefined}
            className={cn("whitespace-nowrap border-b-2 px-3 py-3 text-14", group === key ? "border-brand font-semibold text-brand-text" : "border-transparent text-ink-3 hover:text-navy")}
          >
            {label}
            {count[key] != null && <span className={`${trailing} ml-1.5 font-normal tabular-nums`}>{count[key]}</span>}
          </Link>
        ))}
      </nav>
      {subViews[group] && (
        <nav aria-label="하위 보기" className="mb-5 inline-flex gap-1 rounded-r6 bg-line p-1">
          {subViews[group]!.map(([key, label]) => (
            <Link key={key} href={href(group, key)} scroll={false} aria-current={view === key ? "page" : undefined}
              className={cn("inline-flex h-ctl-sm items-center whitespace-nowrap rounded-r6 px-3 text-13", view === key ? "bg-surface font-semibold text-brand-text shadow-sm" : "text-ink-2 hover:text-navy")}>
              {label}
            </Link>
          ))}
        </nav>
      )}
      {v && (
        <Drawer open={drawer} onOpenChange={setDrawer} title="원본 무결성" desc={`${d.owner}/${d.name} ${v.version}`}>
          <ModuleIntegrity key={`${d.owner}/${d.name}:${v.version}`} owner={d.owner} name={d.name} version={v.version} />
        </Drawer>
      )}
      {group === "settings" ? (
        <ModuleSettings detail={d} reload={r.retry} />
      ) : group === "versions" && view === "list" ? (
        <Versions base={base} detail={d} />
      ) : !v ? (
        <EmptyState title="아직 등록된 버전이 없습니다." />
      ) : group === "use" && view === "use" ? (
        v.state === "STORED" ? (
          <ModuleUse key={`${d.owner}/${d.name}@${v.version}`} detail={d} version={v} onOpenIntegrity={() => setDrawer(true)} />
        ) : (
          <EmptyState title="등록이 끝난 버전만 사용할 수 있습니다." />
        )
      ) : group === "versions" && view === "reputation" ? (
        <ReputationEvidence key={`${owner}/${name}/${v.version}`} owner={owner} name={name} version={v.version ?? ""} canCollect={d.is_owner} />
      ) : group === "versions" && view === "trust" ? (
        <TrustExplorer
          key={`${owner}/${name}/${v.version}`}
          owner={owner}
          name={name}
          version={v.version ?? ""}
          versions={d.versions.map((item) => item.version).filter((x): x is string => x !== null)}
        />
      ) : group === "use" ? (
        <Interface version={v} useHref={href("use")} />
      ) : group === "security" ? (
        <Security base={base} version={v} />
      ) : (
        <ModuleSummary detail={d} version={v} base={base} openIntegrity={() => setDrawer(true)} />
      )}
    </div>
  );
}
