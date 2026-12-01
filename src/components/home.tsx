"use client";
import Link from "next/link";
import { CircleX, Package, TriangleAlert } from "lucide-react";
import { api, unwrap } from "@/api/client";
import type { components } from "@/api/generated/schema";
import { useApi } from "@/api/hooks";
import { loginUrl, useAuth } from "./auth";
import { State, Time } from "./live-shared";
import { Alert } from "./ui/alert";
import { buttonVariants } from "./ui/button";
import { StatTile } from "./ui/card";
import { SeverityDonut, SeverityStackBar } from "./ui/charts";
import { EmptyState } from "./ui/states";
import { FailedCard } from "./profile";
import { RepositoryCard } from "./repository-card";
type Activity = components["schemas"]["Activity"];

const activityText: Record<Activity["kind"], string> = {
  published: "등록됨",
  failed: "검사 실패",
  running: "검사 중",
  forked: "가져옴",
};

export function Home() {
  const { loginAvailable } = useAuth();
  const r = useApi(
    (signal) => unwrap(api.GET("/api/me/home", { signal })),
    "me:home",
  );
  if (r.error && /login|401|로그인/i.test(r.error))
    return (
      <div className="mx-auto mt-10 max-w-md rounded-r10 border border-line bg-surface p-8 text-center">
        <h1 className="text-24 font-bold">내 홈</h1>
        <p className="mt-2 text-ink-2">
          로그인하면 내 모듈과 검사 상태를 한곳에서 봅니다.
        </p>
        {loginAvailable && (
          <a
            className={`${buttonVariants()} mt-5`}
            href={loginUrl("/home")}
          >
            GitHub로 로그인
          </a>
        )}
      </div>
    );
  if (!r.data) return <State error={r.error} retry={r.retry} />;
  const d = r.data;
  const owner = d.repositories[0]?.owner;
  const total = d.repositories.length;
  const isPrivate = d.repositories.filter((c) => c.visibility === "PRIVATE").length;
  const failed = d.repositories.filter((c) => c.state === "FAILED").length;
  const sev = d.severity;
  const counts = { critical: sev.critical, high: sev.high, medium: sev.medium, low: sev.low, info: sev.info, unknown: sev.unknown };
  const sevMax = Math.max(1, ...d.repositories.map((c) => (c.badge?.critical_rules ?? 0) + (c.badge?.high_rules ?? 0)));
  const dot = { published: "bg-brand", forked: "bg-brand", failed: "bg-sev-critical", running: "border-2 border-brand bg-surface" } as const;
  return (
    <div className="page-enter space-y-6">
      <div>
        <h1 className="text-32 font-bold">내 홈</h1>
        <p className="mt-2 text-14 text-ink-2">내 모듈의 검사 상태와 확인이 필요한 항목을 한곳에서 봅니다.</p>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <StatTile icon={<Package size={16} aria-hidden />} label="내 모듈" value={total} sub={`공개 ${total - isPrivate} · 비공개 ${isPrivate}`} />
        <StatTile icon={<TriangleAlert size={16} aria-hidden />} label="확인이 필요한 모듈" value={d.attention.length} sub={`실패 ${d.attention.filter((a) => a.reason === "failed").length} · ${d.stale_after_days}일 넘게 검사 안 함 ${d.attention.filter((a) => a.reason !== "failed").length}`} />
        <StatTile icon={<CircleX size={16} aria-hidden />} label="검사 실패" value={failed} sub="소유자에게만 보입니다" />
      </div>

      {d.attention.length > 0 && (
        <section aria-label="확인이 필요한 모듈" className="space-y-2">
          <h2 className="sr-only">확인이 필요한 모듈</h2>
          {d.attention.map((a) => (
            <Alert key={a.name} tone="warning" title={<>
              <Link className="underline" href={owner ? `/@${owner}/${a.name}` : "#"}>{a.name}</Link>
              {" — "}
              {a.reason === "failed" ? "검사에 실패해 등록되지 않았습니다" : `마지막 검사가 ${d.stale_after_days}일보다 오래되었습니다`}
            </>}>
              {a.since && <Time value={a.since} />}
            </Alert>
          ))}
        </section>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <section aria-label="위험도 분포" className="rounded-r10 border border-line bg-surface p-4">
          <h2 className="text-16 font-semibold">위험도 분포</h2>
          <p className="mb-4 mt-1 text-13 text-ink-3">내 모듈 최신 버전의 본체 탐지 {sev.total}건 (예제 제외)</p>
          <SeverityDonut counts={counts} total={sev.total} />
        </section>
        <section aria-label="모듈별 위험 규칙" className="rounded-r10 border border-line bg-surface p-4">
          <h2 className="text-16 font-semibold">모듈별 Critical·High 규칙 종류</h2>
          <p className="mb-4 mt-1 text-13 text-ink-3">모듈별 규칙 종류 수 · 미분류는 건수라 따로 표시</p>
          <ul className="space-y-3">
            {d.repositories.map((c) => (
              <li key={c.name} className="flex items-center gap-3 text-13">
                <span className="w-28 shrink-0 truncate text-ink-2" title={c.name}>{c.name}</span>
                {c.badge ? (
                  <>
                    <SeverityStackBar className="flex-1" max={sevMax} counts={{ critical: c.badge.critical_rules, high: c.badge.high_rules, medium: 0, low: 0, info: 0, unknown: 0 }} />
                    <span className="w-24 shrink-0 text-right text-ink-3">미분류 {c.badge.unknown}건</span>
                  </>
                ) : (
                  <span className="flex-1 text-ink-3">{c.state === "FAILED" ? "분석 실패 · 결과 없음" : "검사 결과 없음"}</span>
                )}
              </li>
            ))}
            {!total && <li className="text-ink-3">모듈이 없습니다.</li>}
          </ul>
        </section>
      </div>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <section aria-label="내 모듈">
          <h2 className="text-20 font-semibold">
            내 모듈 <span className="text-14 font-normal text-ink-3">{total}</span>
          </h2>
          {total === 0 ? (
            <div className="mt-3">
              <EmptyState title="아직 모듈이 없습니다." desc="올리기나 탐색에서 가져와 보세요."
                action={<Link className={buttonVariants()} href="/new">모듈 올리기</Link>} />
            </div>
          ) : (
            <div className="mt-3 grid gap-4 md:grid-cols-2">
              {d.repositories.map((card) =>
                card.state === "FAILED" ? (
                  <FailedCard key={card.name} card={card} onChange={r.retry} />
                ) : (
                  <RepositoryCard key={card.name} card={card} />
                ),
              )}
            </div>
          )}
        </section>
        <section aria-label="최근 활동" className="h-fit rounded-r10 border border-line bg-surface p-4">
          <h2 className="text-16 font-semibold">최근 활동</h2>
          <p className="mt-1 text-13 text-ink-3">활동 타임라인</p>
          {d.activity.length === 0 ? (
            <p className="mt-3 text-13 text-ink-3">활동이 없습니다.</p>
          ) : (
            <ol className="mt-4 space-y-4 border-l border-line pl-4">
              {d.activity.map((a, i) => (
                <li key={i} className="relative">
                  <span aria-hidden className={`absolute -left-[22px] top-1.5 h-3 w-3 rounded-full ${dot[a.kind]}`} />
                  <Link className="font-semibold text-ink hover:underline" href={owner ? `/@${owner}/${a.name}` : "#"}>{a.name}</Link>
                  {a.version && <span className="text-13 text-ink-3"> {a.version}</span>}
                  <span className={`text-13 ${a.kind === "failed" ? "text-sev-critical-fg" : "text-ink-2"}`}> · {activityText[a.kind]}</span>
                  <p className="text-13 text-ink-3"><Time value={a.at} /></p>
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>
    </div>
  );
}
