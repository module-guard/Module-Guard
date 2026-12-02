"use client";
import Link from "next/link";
import { ArrowRight, Check, CircleSlash, Code2, GitCompare, GitFork, ScanSearch, TriangleAlert } from "lucide-react";
import { api, unwrap } from "@/api/client";
import type { components } from "@/api/generated/schema";
import { useApi } from "@/api/hooks";
import { useAuth } from "./auth";
import { tabQuery } from "@/lib/module-tabs";
import { Markdown } from "./markdown";
import { Card } from "./ui/card";
import { Term } from "./ui/term";
import { Donut, SeverityDonut, SeverityStackBar, type Counts } from "./ui/charts";
import { HashChip } from "./ui/hash-chip";
import { buttonVariants } from "./ui/button";
import { ExampleNote } from "./live-shared";

type Detail = components["schemas"]["RepositoryDetail"];
type Version = components["schemas"]["VersionDetail"];
const counts = (s: components["schemas"]["FindingSummary"]): Counts => ({
  critical: s.critical, high: s.high, medium: s.medium, low: s.low, info: s.info, unknown: s.unknown,
});
const link = "inline-flex items-center gap-1 text-13 font-semibold text-brand-text hover:underline";

function Range({ scanId }: { scanId: string }) {
  const r = useApi((signal) => unwrap(api.GET("/api/scans/{scan_id}", { params: { path: { scan_id: scanId } }, signal })), `summary-scan:${scanId}`);
  const stages = Object.values(r.data?.analysis?.stages ?? {});
  if (!r.data) return <p className="text-13 text-ink-3">{r.error ? "분석 범위를 불러오지 못했습니다." : "불러오는 중…"}</p>;
  if (!stages.length) return <p className="text-13 text-ink-3">기록된 분석 단계가 없습니다. 분석 범위 밖의 코드까지 검사했다는 의미는 아닙니다.</p>;
  const done = stages.filter((s) => s.status === "COMPLETED").length;
  const partial = stages.filter((s) => s.status === "PARTIAL").length;
  const skipped = stages.filter((s) => s.status === "SKIPPED").length;
  const failed = stages.filter((s) => s.status === "FAILED").length;
  const pct = Math.round((done / stages.length) * 100);
  return (
    <div className="flex flex-col items-center gap-3">
      <Donut data={[{ key: "done", value: done, color: "#6D5DFB" }, { key: "rest", value: stages.length - done, color: "#E7E9F2" }]} value={`${pct}%`} label="단계 완료" />
      <p className="text-13 text-ink-3">{stages.length}단계 중 {done}단계 완료</p>
      <div className="flex flex-wrap justify-center gap-2 text-12 font-semibold">
        {partial > 0 && <span className="inline-flex h-6 items-center gap-1 rounded-full bg-sev-medium-bg px-2 text-sev-medium-fg"><TriangleAlert size={14} aria-hidden />부분 분석 {partial}단계</span>}
        {skipped > 0 && <span className="inline-flex h-6 items-center gap-1 rounded-full bg-sev-info-bg px-2 text-sev-info-fg"><CircleSlash size={14} aria-hidden />건너뜀 {skipped}단계</span>}
        {failed > 0 && <span className="inline-flex h-6 items-center gap-1 rounded-full bg-sev-critical-bg px-2 text-sev-critical-fg">실패 {failed}단계</span>}
      </div>
    </div>
  );
}

/** 개요: "써도 되는지 판단할 근거" 4장 + "이 모듈로 할 수 있는 일" 4장 + README. */
export function ModuleSummary({ detail, version, base, openIntegrity }: { detail: Detail; version: Version; base: string; openIntegrity: () => void }) {
  const { user, loginAvailable } = useAuth();
  const scan = version.scan;
  // 모듈 상세 응답의 integrity 가 /integrity 와 같은 값을 준다. source_commit_status 가 없는 옛 서버에서만 따로 조회한다.
  const legacy = version.integrity?.source_commit_status === undefined;
  const integrity = useApi(
    (signal) =>
      legacy
        ? unwrap(
            api.GET("/api/repositories/{owner}/{name}/integrity", {
              signal,
              params: { path: { owner: detail.owner, name: detail.name }, query: { version: version.version || undefined } },
            }),
          )
        : Promise.resolve(undefined),
    `summary-integrity:${detail.owner}/${detail.name}:${version.version}:${legacy}`,
  );
  const info = integrity.data ?? version.integrity;
  // 값이 없을 때 이유를 말한다: 업로드는 commit 이 원래 없고, 원격 소스는 기록되지 않았을 수 있다.
  const commitNote =
    info?.source_commit_status === "NOT_APPLICABLE"
      ? "업로드는 commit이 없습니다"
      : info?.source_commit_status === "NOT_RECORDED"
        ? "기록되지 않았습니다"
        : "아직 없음";
  const q = (g: Parameters<typeof tabQuery>[0], v?: Parameters<typeof tabQuery>[1]) => `${base}?${tabQuery(g, v, version.version !== detail.latest_version ? version.version : null)}`.replace(/\?$/, "");
  const trend = detail.versions.filter((v) => v.scan).slice(0, 5);
  const max = Math.max(1, ...trend.map((v) => v.scan!.summary.total));
  const chain = [
    ["원본 Commit", info?.source_commit_sha],
    ["Manifest", info?.manifest_sha256],
    ["tar.gz", info?.snapshot_sha256],
    ["기본 ZIP", info?.zip_sha256],
  ] as const;
  const actions = [
    { title: "사용하기", icon: Code2, text: "변수를 채우면 바로 쓸 main.tf와 zip이 만들어집니다.", href: q("use"), cta: "변수 채우기" },
    ...(!detail.is_owner && detail.latest_version && (user || loginAvailable)
      ? [{ title: "가져오기", icon: GitFork, text: "내 저장소로 복사해 검사 결과와 함께 관리합니다.", href: "", cta: "가져오기" }]
      : []),
    { title: "버전 비교", icon: GitCompare, text: "두 버전 사이의 리소스·연결·탐지 변화를 봅니다.", href: q("versions", "trust"), cta: "비교하기" },
    { title: "상세 검사", icon: ScanSearch, text: "규칙·파일·데이터 흐름 근거를 하나씩 탐색합니다.", href: scan ? `${base}/scans/${scan.id}` : q("security"), cta: "검사 상세 열기" },
  ];
  return (
    <div className="space-y-8">
      <section aria-labelledby="evidence">
        <h2 id="evidence" className="text-20 font-semibold">써도 되는지 판단할 근거</h2>
        <p className="mt-1 text-13 text-ink-3">카드를 누르면 해당 탭으로 이동합니다. 탐지 0건이 안전을 뜻하지는 않습니다.</p>
        <div className="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <Card title={`보안 · 본체 탐지 ${scan?.summary.total ?? 0}건`} desc={scan ? undefined : "아직 검사 결과가 없습니다."}>
            {scan && <SeverityDonut counts={counts(scan.summary)} total={scan.summary.total} />}
            {scan && <div className="mt-2"><ExampleNote summary={scan.scope_summary} /></div>}
            <Link className={`${link} mt-3`} href={q("security")}>보안 탭에서 보기 <ArrowRight size={14} aria-hidden /></Link>
          </Card>
          <Card title="분석 범위" desc={scan ? undefined : "검사가 끝나면 표시됩니다."}>
            {scan && <Range scanId={scan.id} />}
            {scan && <p className="mt-3 text-13 text-ink-3">탐지 0건이어도 미분석 구간의 안전을 뜻하지 않습니다.</p>}
            {scan && <Link className={`${link} mt-2`} href={`${base}/scans/${scan.id}`}>누락 범위 보기 <ArrowRight size={14} aria-hidden /></Link>}
          </Card>
          <Card title={<><Term k="무결성">무결성</Term> 체인</>} desc="해시 일치는 파일 동일성만 확인합니다.">
            <ul className="space-y-2">
              {chain.map(([label, value]) => (
                <li key={label} className="flex items-center justify-between gap-2 text-13">
                  <span className="flex items-center gap-2 text-ink-2">
                    <Check size={16} className={value ? "text-ok" : "text-ink-3"} aria-hidden />
                    {label}
                  </span>
                  {value ? <HashChip value={value} head={6} tail={6} /> : <span className="text-ink-3">{label === "원본 Commit" ? commitNote : "아직 없음"}</span>}
                </li>
              ))}
            </ul>
            <button type="button" onClick={openIntegrity} className={`${link} mt-3`}>해시·파일별 확인 열기 <ArrowRight size={14} aria-hidden /></button>
          </Card>
          <Card title={`버전 · ${detail.versions.length}개`} desc="버전별 탐지 추이(본체 기준)">
            <ul className="space-y-2.5">
              {trend.map((v) => (
                <li key={v.version} className="flex items-center gap-3 text-13">
                  <span className="w-14 shrink-0 font-semibold text-ink">{v.version}</span>
                  <SeverityStackBar counts={counts(v.scan!.summary)} max={max} className="flex-1" />
                  {v.version === detail.latest_version && <span className="text-12 text-ink-3">최신</span>}
                </li>
              ))}
              {!trend.length && <li className="text-13 text-ink-3">검사된 버전이 없습니다.</li>}
              {trend.length === 1 && <li className="text-13 text-ink-3">버전이 1개뿐입니다. 버전이 하나 더 등록되면 추이가 나타납니다.</li>}
            </ul>
            <Link className={`${link} mt-3`} href={q("versions", "trust")}>버전 비교하기 <ArrowRight size={14} aria-hidden /></Link>
          </Card>
        </div>
      </section>
      <section aria-labelledby="actions">
        <h2 id="actions" className="text-20 font-semibold">이 모듈로 할 수 있는 일</h2>
        <div className="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          {actions.map(({ title, icon: Icon, text, href, cta }) => (
            <Card key={title} title={title}>
              <div className="flex gap-3">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-r6 bg-brand-soft text-brand-text"><Icon size={20} aria-hidden /></span>
                <p className="text-13 text-ink-2">{text}</p>
              </div>
              {href ? (
                <Link href={href} className={`${buttonVariants({ variant: "secondary", size: "sm" })} mt-3`}>{cta}</Link>
              ) : (
                <button type="button" onClick={() => document.getElementById("fork-trigger")?.click()} className={`${buttonVariants({ variant: "secondary", size: "sm" })} mt-3`}>{cta}</button>
              )}
            </Card>
          ))}
        </div>
      </section>
      <Card title="README">
        {version.readme ? <Markdown>{version.readme}</Markdown> : <p className="text-13 text-ink-3">README가 없습니다.</p>}
      </Card>
    </div>
  );
}
