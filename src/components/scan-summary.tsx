"use client";
import { useState } from "react";
import { CheckCircle2, ChevronRight, CircleDashed, CircleX, FileX, FileCheck2, Link2Off, Loader, Package, SkipForward, TriangleAlert } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Scan } from "./live-shared";
import { StatTile } from "./ui/card";
import { SeverityDonut } from "./ui/charts";

export const stageNames = [
  ["collect", "소스 수집", 0],
  ["checkov", "Checkov 보안 검사", 1],
  ["parse", "Terraform 코드 분석", 0],
  ["graph", "의존성 그래프", 3],
  ["source_trust", "공급망 신뢰", 2],
  ["data_flow", "데이터 흐름", 4],
  ["correlation", "상관 위험", 5],
  ["persistence", "결과 저장", 0],
] as const;

export function stageStatus(s: Scan, key: string) {
  if (s.failed_stage === key) return "FAILED";
  if (key !== "collect") return s.analysis?.stages?.[key]?.status || "PENDING";
  // 업로드한 모듈은 commit이 없다. 분석이 시작됐으면 수집은 끝난 것이다.
  if (s.commit_hash || s.analysis) return "COMPLETED";
  if (s.status === "COLLECTING") return "RUNNING";
  return s.status === "FAILED" ? "FAILED" : "PENDING";
}

const look: Record<string, { box: string; Icon: typeof CheckCircle2; word: string }> = {
  COMPLETED: { box: "bg-ok-bg text-ok-fg", Icon: CheckCircle2, word: "완료" },
  PARTIAL: { box: "bg-sev-medium-bg text-sev-medium-fg", Icon: TriangleAlert, word: "부분 분석" },
  FAILED: { box: "bg-sev-critical-bg text-sev-critical-fg", Icon: CircleX, word: "실패" },
  SKIPPED: { box: "bg-sev-info-bg text-sev-info-fg", Icon: SkipForward, word: "건너뜀" },
  RUNNING: { box: "bg-brand-soft text-brand-text", Icon: Loader, word: "진행 중" },
  PENDING: { box: "hatch", Icon: CircleDashed, word: "대기" },
};

/** pen.dev PipelineStep ×8. 단계를 누르면 해당 탭으로 이동한다(탭이 있는 단계만).
 * 모바일(390)에서는 세로 목록으로 앞 4단계만 보이고 나머지는 "외 N단계 (펼치기)"로 연다. */
export function Pipeline({ scan, onOpenTab }: { scan: Scan; onOpenTab: (tab: number) => void }) {
  const [all, setAll] = useState(false);
  return (
    <>
    <ol aria-label="분석 파이프라인" className="grid grid-cols-1 gap-2 sm:grid-cols-4 xl:flex xl:items-stretch">
      {stageNames.map(([key, label, tab], i) => {
        const status = stageStatus(scan, key);
        const { box, Icon, word } = look[status] ?? look.PENDING;
        const inner = (
          <>
            <span className="flex items-center gap-1.5 text-13 font-semibold"><Icon size={16} aria-hidden />{i + 1}</span>
            <span className="mt-1 block text-14 font-semibold">{label}</span>
            <span className="mt-1 block text-13">{word}</span>
          </>
        );
        return (
          <li key={key} className={cn("flex flex-1 items-center gap-1", i >= 4 && !all && "max-sm:hidden")}>
            {tab ? (
              <button type="button" onClick={() => onOpenTab(tab)} className={cn("min-w-0 flex-1 rounded-r10 p-3 text-left", box)}>{inner}</button>
            ) : (
              <div className={cn("min-w-0 flex-1 rounded-r10 p-3", box)}>{inner}</div>
            )}
            {i < stageNames.length - 1 && <ChevronRight size={16} aria-hidden className="hidden shrink-0 text-ink-3 xl:block" />}
          </li>
        );
      })}
    </ol>
    {!all && (
      <button type="button" onClick={() => setAll(true)} className="mt-1 text-13 font-semibold text-brand-text sm:hidden">
        … 외 {stageNames.length - 4}단계 (펼치기)
      </button>
    )}
    </>
  );
}

/** 단계 현황을 한 문장으로. 부분·건너뜀·실패를 숨기지 않는다. */
export function pipelineSentence(scan: Scan) {
  const st = stageNames.map(([k]) => stageStatus(scan, k));
  const n = (s: string) => st.filter((x) => x === s).length;
  const parts = [`${st.length}단계 중 ${n("COMPLETED")}단계가 끝났고`];
  const rest = [n("PARTIAL") && `${n("PARTIAL")}단계는 일부만`, n("FAILED") && `${n("FAILED")}단계는 실패`, n("SKIPPED") && `${n("SKIPPED")}단계는 건너뛰었`, n("RUNNING") + n("PENDING") && `${n("RUNNING") + n("PENDING")}단계는 아직 끝나지 않았`].filter(Boolean);
  return rest.length ? `${parts[0]} ${rest.join(", ")}습니다` : `${st.length}단계가 모두 끝났습니다`;
}

export function SummaryOverview({ scan: s, onOpenTab }: { scan: Scan; onOpenTab: (tab: number) => void }) {
  const a = s.analysis;
  const parsed = a?.files_parsed ?? 0;
  const failed = a?.files_failed ?? 0;
  const total = parsed + failed;
  return (
    <div className="space-y-4">
      <Pipeline scan={s} onOpenTab={onOpenTab} />
      <section aria-label="분석 요약" className={cn("rounded-r10 border border-line bg-surface p-4")}>
        <h2 className="text-16 font-semibold">{pipelineSentence(s)}</h2>
        <p className="mt-1 text-13 text-ink-3">분석 파이프라인 · 단계를 누르면 해당 탭으로 이동합니다</p>
      </section>
      {a && (
        <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
          <StatTile icon={<FileCheck2 size={16} aria-hidden />} label="분석 성공 파일" value={parsed} sub="Terraform 파일 기준" />
          <StatTile icon={<FileX size={16} aria-hidden />} label="분석 실패 파일" value={failed} sub="구문 오류·크기 제한" />
          <StatTile icon={<Link2Off size={16} aria-hidden />} label="미해결 참조" value={a.unresolved_references} sub="의존 대상을 확인하지 못함" />
          <StatTile icon={<Package size={16} aria-hidden />} label="외부 모듈" value={a.external_modules} sub="내부 코드는 미분석" />
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        {a && (
          <section className="rounded-r10 border border-line bg-surface p-4">
            <h2 className="text-16 font-semibold">{total ? `파일 ${total}개 중 ${failed}개를 분석하지 못했습니다` : "분석한 파일이 없습니다"}</h2>
            <p className="mt-1 text-13 text-ink-3">파일 분석 성공/실패</p>
            <div className="mt-4 flex gap-4 text-13">
              <span className="flex items-center gap-1.5"><i className="h-3 w-3 rounded-sm bg-ok" />성공 <b className="tabular-nums">{parsed}</b></span>
              <span className="flex items-center gap-1.5"><i className="h-3 w-3 rounded-sm bg-sev-critical" />실패 <b className="tabular-nums">{failed}</b></span>
            </div>
            <div role="img" aria-label={`성공 ${parsed}, 실패 ${failed}`} className="mt-2 flex h-3 overflow-hidden rounded-full bg-line">
              {parsed > 0 && <span className="bg-ok" style={{ flex: parsed }} />}
              {failed > 0 && <span className="bg-sev-critical" style={{ flex: failed }} />}
            </div>
            <p className="mt-3 text-13 text-ink-3">파일 수는 구조 분석 파서 기준이며 Checkov 검사 범위와 다를 수 있습니다.</p>
          </section>
        )}
        <section className="rounded-r10 border border-line bg-surface p-4">
          <h2 className="text-16 font-semibold">본체 탐지 {s.summary.total}건</h2>
          <p className="mb-4 mt-1 text-13 text-ink-3">위험도 분포{s.scope_summary?.example?.total ? ` (예제 ${s.scope_summary.example.total}건 별도)` : ""}</p>
          <SeverityDonut counts={{ critical: s.summary.critical, high: s.summary.high, medium: s.summary.medium, low: s.summary.low, info: s.summary.info, unknown: s.summary.unknown }} total={s.summary.total} />
          <p className="mt-3 text-13 text-ink-3">
            {s.duration_ms != null && <>소요 시간 {(s.duration_ms / 1000).toFixed(1)}초 · </>}
            {s.finished_at && <>검사 시각 {new Date(s.finished_at).toLocaleString("ko-KR")}</>}
          </p>
        </section>
      </div>
    </div>
  );
}
