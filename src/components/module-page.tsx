"use client";
import { useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ChevronRight, Code2, Lock, Upload } from "lucide-react";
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
import { SeverityDonut, SeverityStackBar, type Counts } from "./ui/charts";
import { Drawer } from "./ui/drawer";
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

function Interface({ version }: { version: Version }) {
  const variables = version.variables as Variable[] | null;
  const outputs = version.outputs as Variable[] | null;
  if (variables == null || outputs == null)
    return <EmptyState title="이 버전에서는 입력·출력 정보를 읽지 못했습니다." />;
  const required = variables.filter((v) => v.required).length;
  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-3">
        <StatTile label="입력 변수" value={variables.length} sub={`필수 ${required}개 · 선택 ${variables.length - required}개`} />
        <StatTile label="출력" value={outputs.length} />
        <StatTile label="민감 값" value={variables.filter((v) => v.sensitive).length} sub="sensitive 로 표시된 변수" />
      </div>
      <section>
        <h2 className="mb-3 text-16 font-semibold">입력 <span className="font-normal tabular-nums text-ink-3">{variables.length}</span></h2>
        {variables.length ? (
          <div className="overflow-x-auto rounded-r10 border border-line bg-surface">
            <table className="w-full border-collapse">
              <thead><tr>{["이름", "타입", "기본값", "설명"].map((x) => <th key={x} className={th}>{x}</th>)}</tr></thead>
              <tbody>
                {variables.map((v) => (
                  <tr key={v.name}>
                    <td className={td}>
                      <code className="text-13">{v.name}</code>
                      {v.required && <span className="ml-2 inline-flex h-6 items-center rounded-full bg-brand-soft px-2 text-12 font-semibold text-brand-text">필수</span>}
                    </td>
                    <td className={td}><code className="block max-w-56 truncate text-12" title={v.type || undefined}>{v.type || "—"}</code></td>
                    <td className={td}><code className="block max-w-48 truncate text-12" title={v.default || undefined}>{v.required ? "—" : (v.default ?? "—")}</code></td>
                    <td className={`${td} min-w-64 text-ink-2`}>{v.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <EmptyState title="입력 변수가 없습니다." />}
      </section>
      <section>
        <h2 className="mb-3 text-16 font-semibold">출력 <span className="font-normal tabular-nums text-ink-3">{outputs.length}</span></h2>
        {outputs.length ? (
          <div className="overflow-x-auto rounded-r10 border border-line bg-surface">
            <table className="w-full border-collapse">
              <thead><tr>{["이름", "설명"].map((x) => <th key={x} className={th}>{x}</th>)}</tr></thead>
              <tbody>
                {outputs.map((o) => (
                  <tr key={o.name}>
                    <td className={td}><code className="text-13">{o.name}</code></td>
                    <td className={`${td} text-ink-2`}>{o.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <EmptyState title="출력이 없습니다." />}
      </section>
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
  return (
    <div className="space-y-6">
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
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatTile label="탐지" value={s.total} sub="본체 기준, 예제 제외" />
        <StatTile label="Critical" value={s.critical} />
        <StatTile label="High" value={s.high} />
        <StatTile label="미분류" value={s.unknown} sub="심각도를 제공하지 않은 탐지" />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={<>위험도 분포 <span className="ml-1 text-13 font-normal tabular-nums text-ink-3">탐지 {s.total}</span></>}>
          <SeverityDonut counts={counts(s)} total={s.total} />
          <SeverityStackBar counts={counts(s)} className="mt-4" />
          <ExampleNote summary={scan.scope_summary} />
        </Card>
        {version.scanner_breakdown && (
          <Card title="검사 도구별">
            {Object.entries(version.scanner_breakdown).map(([k, v]) => (
              <p key={k} className="flex justify-between border-t border-line py-2 text-14 first:border-0">
                <span className="text-ink-2">{scannerNames[k] || k}</span>
                <strong className="tabular-nums">{v}</strong>
              </p>
            ))}
          </Card>
        )}
      </div>
      <Link href={`${base}/scans/${scan.id}`} className="inline-block text-14 font-semibold text-brand-text hover:underline">상세 보기 →</Link>
    </div>
  );
}

function Versions({ base, detail }: { base: string; detail: Detail }) {
  const max = Math.max(1, ...detail.versions.map((v) => v.scan?.summary.total ?? 0));
  return (
    <ul className="divide-y divide-line overflow-hidden rounded-r10 border border-line bg-surface">
      {detail.versions.map((v, i) => (
        <li key={`${v.version}:${i}`} className="flex flex-wrap items-center gap-3 px-4 py-3">
          {v.state === "STORED" ? (
            <Link href={`${base}?${tabQuery("versions", "list", v.version)}`} className="w-16 text-14 font-semibold text-brand-text hover:underline">{v.version}</Link>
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
  return (
    <div className="page-enter">
      <nav aria-label="경로" className="mb-4 flex items-center gap-2 text-13 text-ink-3">
        <Link href="/explore" className="hover:text-navy">탐색</Link>
        <ChevronRight size={14} aria-hidden />
        <Link href={`/@${d.owner}`} className="hover:text-navy">@{d.owner}</Link>
        <ChevronRight size={14} aria-hidden />
        <span aria-current="page" className="font-semibold text-ink">{d.name}</span>
      </nav>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="flex flex-wrap items-center gap-3 break-all text-32 font-bold">
            <span>
              <Link className="font-normal text-ink-3 hover:text-brand-text" href={`/@${d.owner}`}>@{d.owner}</Link>
              <span className="font-normal text-ink-3"> / </span>
              {d.name}
            </span>
            {v && (
              <span className="text-14">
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
              </span>
            )}
          </h1>
          {d.description && <p className="mt-2 max-w-3xl text-14 text-ink-2">{d.description}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {v?.state === "STORED" && (
            <Link href={href("use")} className={buttonVariants()}>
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
      <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-13 text-ink-3">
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
          <ModuleUse key={`${d.owner}/${d.name}@${v.version}`} detail={d} version={v} />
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
        <Interface version={v} />
      ) : group === "security" ? (
        <Security base={base} version={v} />
      ) : (
        <ModuleSummary detail={d} version={v} base={base} openIntegrity={() => setDrawer(true)} />
      )}
    </div>
  );
}
