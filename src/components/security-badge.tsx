import Link from "next/link";
import type { components } from "@/api/generated/schema";
import { CircleX, Loader, Shield, ShieldAlert, TriangleAlert } from "lucide-react";
import { Time } from "./live-shared";
import { Tooltip } from "./ui/tooltip";

/**
 * 위험 수준과 분석 완전성을 함께 표시하는 배지. 숫자는 탐지 건수가 아니라 규칙 종류 수다.
 * "안전"이라고 단정하지 않고, 언제 어떤 버전을 검사했는지 항상 함께 보여 준다.
 */
export function SecurityBadge({
  criticalRules,
  highRules,
  unknown = 0,
  version,
  scannedAt,
  scanStatus,
  partialResult = false,
  scanHref,
  showScan = true,
}: {
  criticalRules: number;
  highRules: number;
  unknown?: number;
  version?: string | null;
  scannedAt?: string | null;
  scanStatus?: components["schemas"]["ScanStatus"] | null;
  partialResult?: boolean;
  /** Only supplied for a scan returned by the access-controlled API. */
  scanHref?: string | null;
  /** 카드처럼 검사 버전·시각을 다른 곳에 보여 줄 때 false. */
  showScan?: boolean;
}) {
  const level = criticalRules ? "danger" : highRules ? "caution" : "none";
  const completeness =
    scanStatus === "FAILED"
      ? "분석 실패"
      : !scanStatus
        ? "미검사"
        : scanStatus !== "COMPLETED"
          ? "분석 중"
          : partialResult
            ? "부분 분석"
            : null;
  const risk = criticalRules
    ? `위험 ${criticalRules}종`
    : highRules
      ? `주의 ${highRules}종`
      : null;
  const label =
    [
      risk,
      completeness,
      partialResult && completeness !== "부분 분석" ? "부분 분석" : null,
    ]
      .filter(Boolean)
      .join(" · ") || "Critical·High 없음";
  // 색만으로 구분하지 않도록 아이콘과 글자를 함께 쓴다.
  const style = criticalRules
    ? "bg-sev-critical-bg text-sev-critical-fg"
    : highRules
      ? "bg-sev-high-bg text-sev-high-fg"
      : completeness === "분석 실패"
        ? "bg-sev-critical-bg text-sev-critical-fg"
        : completeness === "분석 중"
          ? "bg-brand-soft text-brand-text"
          : completeness === "부분 분석"
            ? "bg-sev-medium-bg text-sev-medium-fg"
            : "bg-sev-info-bg text-sev-info-fg";
  const Icon = criticalRules
    ? ShieldAlert
    : highRules || completeness === "부분 분석"
      ? TriangleAlert
      : completeness === "분석 실패"
        ? CircleX
        : completeness === "분석 중"
          ? Loader
          : Shield;
  const detail = [
    level === "danger"
      ? `Critical 규칙 ${criticalRules}종이 탐지되었습니다.`
      : level === "caution"
        ? `High 규칙 ${highRules}종이 탐지되었습니다.`
        : completeness
          ? `${completeness}: 전체 검사 완료를 확인할 수 없습니다.`
          : "Critical·High 규칙이 탐지되지 않았습니다.",
    partialResult && "일부 분석의 범위 또는 정밀도에 제한이 있을 수 있습니다. 검사 상세의 분석 범위와 진단을 확인하세요.",
    unknown > 0 && `심각도 미분류 ${unknown}건은 포함되지 않았습니다.`,
    "자세한 건수는 보안 탭에서 확인하세요.",
  ]
    .filter(Boolean)
    .join(" ");
  const badgeClass = `inline-flex h-6 items-center gap-1 whitespace-nowrap rounded-full px-2 text-12 font-semibold ${style}`;
  const content = (
    <>
      <Icon size={16} aria-hidden />
      {label}
    </>
  );
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Tooltip content={detail}>
        {scanHref && scanStatus ? (
          <Link
            href={scanHref}
            className={`${badgeClass} relative z-10`}
            aria-label={`${label} · 검사 상세 보기`}
          >
            {content}
          </Link>
        ) : (
          <span tabIndex={0} className={badgeClass}>
            {content}
          </span>
        )}
      </Tooltip>
      {showScan && scannedAt && (
        <span className="whitespace-nowrap text-12 text-ink-3">
          검사: {version} · <Time value={scannedAt} />
        </span>
      )}
    </span>
  );
}
