import Link from "next/link";
import { Copy, GitFork, Lock, Star } from "lucide-react";
import type { components } from "@/api/generated/schema";
import { Time } from "./live-shared";
import { SecurityBadge } from "./security-badge";
export type Card = components["schemas"]["RepositoryCard"];

/**
 * 막대에는 규칙 종류 수(Critical·High·Medium·Low)를 그린다. Medium/Low는 완료된 검사에서만 알려지므로
 * (null이면 모른다) 모를 때는 Critical·High만 그리고, 0과 구별한다.
 */
function SeverityStackBar({ critical, high, medium, low }: { critical: number; high: number; medium: number | null; low: number | null }) {
  const m = medium ?? 0;
  const l = low ?? 0;
  const total = critical + high + m + l;
  if (!total) return null;
  const label = `Critical ${critical}종, High ${high}종${medium != null ? `, Medium ${m}종, Low ${l}종` : ""}`;
  return (
    <div role="img" aria-label={label} className="flex h-2 w-4/5 overflow-hidden rounded-full bg-line">
      {critical > 0 && <span className="bg-sev-critical" style={{ flex: critical }} />}
      {high > 0 && <span className="bg-sev-high" style={{ flex: high }} />}
      {m > 0 && <span className="bg-sev-medium" style={{ flex: m }} />}
      {l > 0 && <span className="bg-sev-low" style={{ flex: l }} />}
    </div>
  );
}

function caption(card: Card) {
  const b = card.badge;
  if (!b) {
    if (card.state === "FAILED") return "검사에 실패했습니다 · 소유자에게만 보입니다";
    if (card.state === "PENDING") return "검사가 끝나면 등록됩니다";
    return "아직 검사하지 않았습니다";
  }
  const minor = b.medium_rules != null && b.low_rules != null ? ` · Medium ${b.medium_rules}종 · Low ${b.low_rules}종` : "";
  if (!b.critical_rules && !b.high_rules) {
    // 배지와 같은 완료 여부 기준: 끝나지 않았거나 일부만 분석한 검사의 0건은 "없음"이 아니다.
    if (b.scan_status === "FAILED") return "검사에 실패해 결과가 확정되지 않았습니다 · 안전 보증 아님";
    if (b.scan_status && b.scan_status !== "COMPLETED") return "분석이 끝나면 결과가 확정됩니다 · 안전 보증 아님";
    if (b.partial_result) return "부분 분석 · 0건이 미분석 구간의 안전을 뜻하지 않습니다";
    return `분석 범위 내 Critical·High 규칙 없음${minor} · 안전 보증 아님`;
  }
  return `Critical ${b.critical_rules}종 · High ${b.high_rules}종${minor}${b.unknown ? ` · 미분류 ${b.unknown}건 · 막대에서 제외` : ""}`;
}

/** 탐색과 프로필이 같이 쓰는 모듈 카드. 배지 외의 카드 영역은 모듈 페이지로 이동한다. */
export function RepositoryCard({ card }: { card: Card }) {
  const b = card.badge;
  return (
    <article className="relative flex min-w-0 flex-col gap-3 rounded-r10 border border-line bg-surface p-4 transition-colors hover:border-brand">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          {/* 이름이 먼저, 한 줄로. 주인 이름이 길어도 모듈 이름이 잘리지 않게 따로 둔다. */}
          <h2 className="flex items-center gap-2 text-16 font-semibold text-ink">
            <Link
              href={`/@${card.owner}/${card.name}`}
              className="truncate after:absolute after:inset-0"
              title={card.name}
            >
              {card.name}
            </Link>
            {card.mirror && (
              <span className="inline-flex h-6 shrink-0 items-center gap-1 rounded-r6 bg-sev-info-bg px-2 text-12 font-semibold text-sev-info-fg">
                <Copy size={12} aria-hidden />
                미러
              </span>
            )}
            {card.visibility === "PRIVATE" && (
              <Lock size={14} className="shrink-0 text-ink-3" aria-label="비공개" />
            )}
          </h2>
          <p className="truncate text-13 text-ink-3" title={`@${card.owner}`}>
            @{card.owner}
          </p>
        </div>
        <span className="relative z-10 shrink-0">
          <RepositorySecurityBadge card={card} showScan={false} />
        </span>
      </div>
      <p className="truncate text-14 text-ink-2">{card.description || " "}</p>
      <div className="mt-auto flex flex-col gap-2">
        <SeverityStackBar critical={b?.critical_rules ?? 0} high={b?.high_rules ?? 0} medium={b?.medium_rules ?? null} low={b?.low_rules ?? null} />
        <p className="text-13 text-ink-3">{caption(card)}</p>
        {b?.scanned_at && (
          <p className="text-12 text-ink-3">
            검사: {b.version} · <Time value={b.scanned_at} />
          </p>
        )}
      </div>
      <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-13 text-ink-3">
        {card.provider && <span>{card.provider}</span>}
        <span className="inline-flex items-center gap-1" title="별표">
          <Star size={16} aria-hidden />
          <span className="tabular-nums">{card.star_count}</span>
        </span>
        <span className="inline-flex items-center gap-1" title="가져간 수">
          <GitFork size={16} aria-hidden />
          <span className="tabular-nums">{card.fork_count}</span>
        </span>
        {card.forked_from && (
          <span className="truncate">
            원본: @{card.forked_from.owner}/{card.forked_from.name}
          </span>
        )}
        <span className="ml-auto">
          <Time value={card.updated_at} />
        </span>
      </p>
    </article>
  );
}

/** Shared by published cards and owner-only failed cards. */
export function RepositorySecurityBadge({ card, showScan = true }: { card: Card; showScan?: boolean }) {
  return card.badge ? (
    <SecurityBadge
      criticalRules={card.badge.critical_rules}
      highRules={card.badge.high_rules}
      unknown={card.badge.unknown}
      version={card.badge.version}
      scannedAt={card.badge.scanned_at}
      scanStatus={card.badge.scan_status}
      partialResult={card.badge.partial_result}
      showScan={showScan}
      scanHref={
        card.badge.scan_id
          ? `/@${card.owner}/${card.name}/scans/${card.badge.scan_id}`
          : null
      }
    />
  ) : (
    <SecurityBadge
      criticalRules={0}
      highRules={0}
      scanStatus={
        card.state === "FAILED"
          ? "FAILED"
          : card.state === "PENDING"
            ? "QUEUED"
            : null
      }
    />
  );
}
