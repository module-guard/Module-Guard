"use client";
import { Stepper } from "./ui/stepper";
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Check, ChevronDown, ChevronRight, Copy, FlaskConical, ListChecks, Repeat, Route } from "lucide-react";
import { explainScanError } from "@/api/errors";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import { useAuth } from "./auth";
import { DynamicDemo } from "./dynamic-demo";
import { RiskPaths } from "./risk-paths";
import { ReuseEvidence } from "./reuse-evidence";
import { VerificationTimeline } from "./trust-explorer";
import { ScanProvenance } from "./scan-provenance";
import { IntegritySummary } from "./module-integrity";
import { AiAnalysisHistory } from "./ai-analysis-panel";
import { AttemptLinks, ScanRetry } from "./scan-retry";
import {
  ExampleNote,
  Panel,
  State,
  Badge,
  DemoLabel,
  SeverityBars,
  Time,
  type Scan,
} from "./live-shared";
import { StatTile } from "./ui/card";
import { Notice } from "./scan-visuals";
import { Term } from "./ui/term";
import { Accordion } from "./ui/accordion";
import { buttonVariants } from "./ui/button";
import { Pipeline, pipelineSentence, SummaryOverview } from "./scan-summary";
import { FindingsTab, DependenciesTab, FlowsTab, SupplyOverview } from "./analysis-tabs";
import {
  AnalysisCoverage,
  analysisIncomplete,
  coverageNotice,
} from "./analysis-coverage";
const tabs = [
  { name: "요약" },
  { name: "보안 설정", scanner: "checkov" },
  { name: "공급망", scanner: "source_trust" },
  { name: "의존성" },
  { name: "데이터 흐름" },
  { name: "상관 위험", scanner: "correlation" },
];
function CopyId({ id }: { id: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      title={id}
      aria-label="검사 ID 복사"
      className="flex items-center gap-1 text-13 text-ink-3 hover:text-navy"
      onClick={async () => {
        await navigator.clipboard.writeText(id);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
    >
      {copied ? <Check size={14} /> : <Copy size={14} />}
      {copied ? "복사됨" : "ID 복사"}
    </button>
  );
}
export function ScanResult({ id }: { id: string }) {
  const { user } = useAuth();
  const [tab, setTab] = useState(0);
  const [aiPaths, setAiPaths] = useState<string[][]>([]);
  const [riskOpen, setRiskOpen] = useState(false);
  const [dynamicOpen, setDynamicOpen] = useState(false);
  const [coverageOpen, setCoverageOpen] = useState(false);
  const coverageSummary = useRef<HTMLElement>(null);
  const coverageFocusRequested = useRef(false);
  useEffect(() => {
    // Native toggling must not reclaim focus after the user has moved on.
    if (tab === 0 && coverageOpen && coverageFocusRequested.current) {
      coverageFocusRequested.current = false;
      coverageSummary.current?.focus();
      coverageSummary.current?.scrollIntoView({ block: "nearest" });
    }
  }, [tab, coverageOpen]);
  const r = useApi(
    (s) =>
      unwrap(
        api.GET("/api/scans/{scan_id}", {
          signal: s,
          params: { path: { scan_id: id } },
        }),
      ),
    id,
    (s) => !["COMPLETED", "FAILED"].includes(s.status),
  );
  if (!r.data) return <State {...r} />;
  const s = r.data;
  return (
    <div className="page-enter">
      {s.repository && (
        <nav aria-label="경로" className="mb-4 flex flex-wrap items-center gap-2 text-13 text-ink-3 max-sm:hidden">
          <Link href={`/@${s.repository.owner}/${s.repository.name}`} className="hover:text-navy">모듈 {s.repository.name}</Link>
          <ChevronRight size={14} aria-hidden />
          <span>{s.repository.version}</span>
          <ChevronRight size={14} aria-hidden />
          <span aria-current="page" className="font-semibold text-ink">검사 상세</span>
        </nav>
      )}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-3">
            {/* 화면 제목은 디자인대로 "검사 상세". 어느 모듈인지는 제목의 접근 가능한 이름과 아래 줄에 둔다. */}
            <h1 className="text-32 font-bold">검사 상세<span className="sr-only"> — {s.module.name}</span></h1>
            <Badge value={s.status} />
            {s.partial_result && <Badge value="PARTIAL" />}
          </div>
          {s.repository && (
            <p className="mt-2 text-14 text-ink-2">
              <strong className="mr-2 text-ink">{s.module.name}</strong>
              <Link
                className="font-semibold text-brand-text hover:underline"
                href={`/@${s.repository.owner}/${s.repository.name}`}
              >
                @{s.repository.owner}/{s.repository.name}
              </Link>{" "}
              {s.repository.version} ·{" "}
              {s.repository.visibility === "PRIVATE" ? "비공개" : "공개"}
              {s.status === "COMPLETED"
                ? "로 등록됨"
                : s.status === "FAILED"
                  ? " · 검사에 실패해 등록되지 않았습니다"
                  : " · 검사가 끝나면 등록됩니다"}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <CopyId id={s.id} />
          {s.status === "FAILED" && !s.retried_by && s.repository && user?.login.toLowerCase() === s.repository.owner.toLowerCase() && s.integrity?.integrity_status !== "MISMATCH" && (
            <a href="#scan-retry" className={buttonVariants()}>이 소스로 다시 시도</a>
          )}
        </div>
      </div>
      <DemoLabel demo={s.module.is_demo} />
      <div className="my-4 flex flex-wrap items-center gap-2">
        <AttemptLinks scan={s} />
      </div>
      {r.error && <State error={r.error} retry={r.retry} />}
      <Progress scan={s} />
      <IntegritySummary info={s.integrity} compact />
      <AiAnalysisHistory key={id} scanId={id} onPathChange={setAiPaths} />
      {s.error_message && (
        <Panel>
          <p role="alert" className="text-sev-critical-fg">
            {explainScanError(s.error_message)}
          </p>
          <p className="mt-2">
            완료된 분석 단계의 결과는 아래에서 확인할 수 있습니다.
          </p>
        </Panel>
      )}
      <div id="scan-retry"><ScanRetry scan={s} /></div>
      <nav
        className="my-5 flex gap-1 overflow-x-auto border-b border-line"
        aria-label="검사 결과 탭"
      >
        {tabs.map((t, i) => {
          const count = t.scanner
            ? // 탭의 숫자는 모듈 본체 기준이다(예제·테스트 제외).
              (s.scope_summary?.module_by_scanner ??
                s.analysis?.scanner_breakdown)?.[t.scanner]
            : undefined;
          return (
            <button
              key={t.name}
              className={`whitespace-nowrap border-b-2 px-3 py-3 text-14 ${tab === i ? "border-brand font-semibold text-brand-text" : "border-transparent text-ink-3 hover:text-navy"}`}
              onClick={() => setTab(i)}
              aria-pressed={tab === i}
            >
              {t.name}
              {count != null && (
                <span className="ml-1.5 text-13 font-normal tabular-nums text-ink-3">
                  {count}
                </span>
              )}
            </button>
          );
        })}
      </nav>
      {tab > 0 && ["COMPLETED", "FAILED"].includes(s.status) && (
        <aside
          aria-label="분석 범위 안내"
          className={`my-4 rounded-r10 p-4 text-14 ${analysisIncomplete(s) ? "bg-sev-medium-bg text-sev-medium-fg" : "bg-sev-info-bg text-sev-info-fg"}`}
        >
          <p>{coverageNotice(s)}</p>
          <button
            type="button"
            className="mt-1 min-h-11 font-semibold underline"
            onClick={() => {
              coverageFocusRequested.current = true;
              setTab(0);
              setCoverageOpen(true);
            }}
          >
            분석 범위·누락 원인 보기
          </button>
        </aside>
      )}
      {tab === 0 ? (
        <>
          <SummaryOverview scan={s} onOpenTab={setTab} />
          <AnalysisCoverage
            key={s.id}
            scan={s}
            open={coverageOpen}
            onOpenChange={setCoverageOpen}
            summaryRef={coverageSummary}
          />
          <ScanProvenance key={`provenance:${s.id}`} scan={s} />
          {/* 디자인 o5AInx: 보조 근거는 접힘 행으로 모은다(펼치면 같은 내용) */}
          {s.repository && (
            <Accordion icon={<ListChecks size={16} aria-hidden />} title="검증 타임라인">
              <div className="[&>section]:my-0 [&>section]:border-0 [&>section]:p-0 [&>section>h2]:sr-only [&>section]:pt-3">
                <VerificationTimeline owner={s.repository.owner} name={s.repository.name} version={s.repository.version ?? ""} />
              </div>
            </Accordion>
          )}
          {s.repository && (
            <div className="mt-3">
              <Accordion icon={<Repeat size={16} aria-hidden />} title="검사 재사용 근거">
                <div className="[&>section]:my-0 [&>section]:border-0 [&>section]:p-0 [&>section]:pt-3">
                  <ReuseEvidence owner={s.repository.owner} name={s.repository.name} version={s.repository.version ?? ""} />
                </div>
              </Accordion>
            </div>
          )}
          <div className="mt-3">
            <Accordion icon={<Route size={16} aria-hidden />} title="위험 경로·코드 근거" onToggle={setRiskOpen}>
              {riskOpen && <RiskPaths id={s.id} />}
            </Accordion>
          </div>
          <div className="mt-3">
            <Accordion icon={<FlaskConical size={16} aria-hidden />} title="동적 분석·비실행 데모" onToggle={setDynamicOpen}>
              {dynamicOpen && <DynamicDemo />}
            </Accordion>
          </div>
          <Summary scan={s} />
        </>
      ) : !["COMPLETED", "FAILED"].includes(s.status) ? (
        <Panel>분석 중입니다. 결과 저장이 완료되면 조회할 수 있습니다.</Panel>
      ) : tab === 1 ? (
        <FindingsTab
          key="checkov"
          id={id}
          scanner="checkov"
          examples={s.scope_summary?.example_by_scanner?.checkov ?? 0}
        />
      ) : tab === 2 ? (
        <>
          <SupplyOverview id={id} />
          <FindingsTab
            key="source_trust"
            id={id}
            scanner="source_trust"
            examples={s.scope_summary?.example_by_scanner?.source_trust ?? 0}
          />
        </>
      ) : tab === 3 ? (
        <DependenciesTab id={id} aiPaths={aiPaths} />
      ) : tab === 4 ? (
        <FlowsTab
          id={id}
          partial={s.analysis?.stages?.data_flow?.status === "PARTIAL"}
        />
      ) : (
        <>
          <Notice title="정적 추론입니다 — 실제 실행·통신을 관측한 결과가 아닙니다">
            <Term k="상관 위험">상관 위험</Term>이란? 개별 탐지가 있어도 실제 데이터 흐름이나 의존 근거가 없으면 상관 위험으로 만들지 않습니다. 민감값 내용은 표시하지 않습니다.
          </Notice>
          {s.analysis?.correlation && (
            <div className="my-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
              <StatTile label="상관 위험" value={s.analysis.correlation.findings} sub={`Critical ${s.analysis.correlation.critical} · High ${s.analysis.correlation.high}`} />
              <StatTile label="평가한 규칙" value={s.analysis.correlation.rules_evaluated} sub="평가한 규칙 수" />
              <StatTile label="평가한 경로" value={s.analysis.correlation.paths_evaluated} sub="평가한 경로 수" />
              <StatTile label="억제됨" value={s.analysis.correlation.suppressed} sub="억제된 탐지 · 숨기지 않고 집계" />
            </div>
          )}
          <FindingsTab key="correlation" id={id} scanner="correlation" />
        </>
      )}
    </div>
  );
}
function Progress({ scan: s }: { scan: Scan }) {
  // 진행 중일 때만 보여 준다. 끝난 뒤에는 요약 탭의 파이프라인이 대신한다.
  if (["COMPLETED", "FAILED"].includes(s.status)) return null;
  return (
    <section aria-label="분석 진행" className="my-4 space-y-3 rounded-r10 border border-line bg-surface p-4">
      {/* 디자인 W33q56: 올리기 4단계(검사)를 이 진행 화면에서 이어서 보여 준다 */}
      <Stepper
        steps={[
          { title: "소스 선택", desc: "정할 곳을 고릅니다" },
          { title: "확인", desc: "파일·비밀값 검사" },
          { title: "설정", desc: "이름·공개 여부" },
          { title: "검사", desc: "정적 분석" },
        ]}
        current={4}
      />
      <div>
        <h2 className="text-16 font-semibold">분석 진행 · {pipelineSentence(s)}</h2>
        <p className="mt-1 text-13 text-ink-3">8단계 파이프라인 (Terraform은 실행하지 않습니다)</p>
      </div>
      <Pipeline scan={s} onOpenTab={() => undefined} />
    </section>
  );
}
const stageWords: Record<string, string> = {
  parse: "Terraform 코드",
  graph: "의존성 그래프",
  source_trust: "공급망 신뢰",
  data_flow: "데이터 흐름",
  correlation: "상관 위험",
};
function explainWarning(w: string) {
  const stage = w.match(/^(\w+) analysis is partial/)?.[1];
  return stage && stageWords[stage]
    ? `${stageWords[stage]} 분석이 일부만 완료되었습니다.`
    : w;
}
function Summary({ scan: s }: { scan: Scan }) {
  const internals = Object.entries({
    "Terraform 구성 요소": s.analysis?.entities,
    "의존성 연결": s.analysis?.dependency_edges,
    "데이터 흐름": s.analysis?.data_flow?.flows,
    "검사 완료 시각":
      s.finished_at && new Date(s.finished_at).toLocaleString("ko-KR"),
  }).filter(([, v]) => v != null);
  return (
    <>
      <dl className="mt-8 flex flex-wrap gap-x-12 gap-y-4">
        {s.duration_ms != null && (
          <div>
            <dt className="text-13 text-ink-3">소요 시간</dt>
            <dd className="mt-1 tabular-nums">
              {(s.duration_ms / 1000).toFixed(1)}초
            </dd>
          </div>
        )}
        {s.commit_hash && (
          <div>
            <dt className="text-13 text-ink-3">Commit</dt>
            <dd className="mt-1 font-mono" title={s.commit_hash}>
              {s.commit_hash.slice(0, 12)}
            </dd>
          </div>
        )}
        <div>
          <dt className="text-13 text-ink-3">검사 시각</dt>
          <dd className="mt-1">
            <Time value={s.started_at || s.created_at} />
          </dd>
        </div>
      </dl>
      {s.warnings.length > 0 && (
        <ul className="mt-6 space-y-1 text-xs text-sev-medium-fg">
          {s.warnings.map((w, i) => (
            <li key={i}>{explainWarning(w)}</li>
          ))}
        </ul>
      )}
      {internals.length > 0 && (
        <details className="group mt-6">
          <summary className="flex cursor-pointer list-none items-center gap-1 text-ink-3 hover:text-navy">
            상세 정보
            <ChevronDown
              size={15}
              className="transition group-open:rotate-180"
            />
          </summary>
          <dl className="mt-3 flex flex-wrap gap-x-12 gap-y-4">
            {internals.map(([k, v]) => (
              <div key={k}>
                <dt className="text-13 text-ink-3">{k}</dt>
                <dd className="mt-1 tabular-nums">{v}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </>
  );
}
