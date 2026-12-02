"use client";
import { useState } from "react";
import { Check, ChevronRight, ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import { HashChip } from "./ui/hash-chip";
import { buttonVariants } from "./ui/button";
import { Alert } from "./ui/alert";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import type { components } from "@/api/generated/schema";

type Info = components["schemas"]["IntegrityInfo"];
const labels = {
  VERIFIED: "정상",
  MISMATCH: "불일치",
  UNVERIFIED: "미검증",
  ERROR: "검증 오류",
};

export function IntegrityBadge({ info }: { info?: Info }) {
  return (
    <span className="text-13 text-ink-3">
      무결성: {labels[info?.integrity_status || "UNVERIFIED"]}
    </span>
  );
}

const chipTone = {
  VERIFIED: ["bg-ok-bg text-ok-fg", ShieldCheck],
  MISMATCH: ["bg-sev-critical-bg text-sev-critical-fg", ShieldAlert],
  ERROR: ["bg-sev-critical-bg text-sev-critical-fg", ShieldAlert],
  UNVERIFIED: ["bg-sev-info-bg text-sev-info-fg", ShieldQuestion],
} as const;

/** 헤더의 무결성 칩. 누르면 Drawer가 열린다(원본 해시·파일별 해시·다시 검사). */
export function IntegrityChip({ info, fileCount, onClick }: { info?: Info; fileCount?: number | null; onClick: () => void }) {
  const status = (info?.integrity_status || "UNVERIFIED") as keyof typeof chipTone;
  const [tone, Icon] = chipTone[status] ?? chipTone.UNVERIFIED;
  return (
    <button type="button" onClick={onClick} className={`inline-flex h-ctl-sm items-center gap-2 rounded-full px-3 text-13 font-semibold ${tone}`}>
      <Icon size={16} aria-hidden />
      무결성 {labels[status] ?? labels.UNVERIFIED}
      {fileCount ? ` · 파일 ${fileCount}개` : ""}
      <ChevronRight size={16} aria-hidden />
    </button>
  );
}

export function IntegritySummary({ info, compact = false }: { info?: Info; compact?: boolean }) {
  const hashes = (
    <dl className="space-y-3 text-14">
      {[
        ["원본 Commit SHA", info?.source_commit_sha],
        ["Manifest SHA-256", info?.manifest_sha256],
        ["원본 tar.gz SHA-256", info?.snapshot_sha256],
        ["기본 다운로드 ZIP SHA-256", info?.zip_sha256],
      ].map(([label, value]) => (
        <div key={label} className="flex flex-wrap items-center justify-between gap-2">
          <dt className="flex items-center gap-2 text-13 text-ink-2">
            <Check size={16} aria-hidden className={value ? "text-ok" : "text-ink-3"} />
            {label}
          </dt>
          <dd className="min-w-0">
            {value ? <HashChip value={value} head={10} tail={10} /> : <span className="text-13 text-ink-3">{label === "원본 Commit SHA" ? (info?.source_commit_status === "NOT_APPLICABLE" ? "업로드는 commit이 없습니다" : info?.source_commit_status === "NOT_RECORDED" ? "기록되지 않았습니다" : "아직 없음") : "아직 없음"}</span>}
          </dd>
        </div>
      ))}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <dt className="text-13 text-ink-2">마지막 검증</dt>
        <dd className="text-13">
          {info?.verified_at ? new Date(info.verified_at).toLocaleString("ko-KR") : "미검증"}
        </dd>
      </div>
    </dl>
  );
  return (
    <section aria-label="모듈 무결성" className="my-4 space-y-3 rounded-r10 border border-line bg-surface p-4">
      <h2>원본 무결성 · {labels[info?.integrity_status || "UNVERIFIED"]}</h2>
      {info?.zip_sha256 && (
        <p className="text-14">
          기본 ZIP 무결성 ·{" "}
          {labels[info.artifact_integrity_status || "UNVERIFIED"]}
        </p>
      )}
      {compact ? (
        <details>
          <summary className="cursor-pointer text-13 font-semibold text-brand-text">해시·검증 시각 펼치기</summary>
          <div className="mt-3">{hashes}</div>
        </details>
      ) : (
        hashes
      )}
      {(info?.integrity_status === "MISMATCH" || info?.integrity_status === "ERROR" || !!info?.mismatched_files?.length) && (
        <Alert tone="danger" title={info?.integrity_status === "ERROR" ? "무결성을 확인하지 못했습니다" : `원본과 일치하지 않습니다${info?.download_allowed === false ? " · 다운로드 차단" : ""}`}>
          {info?.mismatched_files?.length ? <p>변경된 파일 {info.mismatched_files.length}개: {info.mismatched_files.join(", ")}.{info?.download_allowed === false ? " 이 버전은 내려받을 수 없습니다." : ""}</p> : <p>{info?.download_allowed === false ? "이 버전은 다시 검사하기 전까지 내려받을 수 없습니다." : "무결성 다시 검사로 상태를 확인하세요."}</p>}
        </Alert>
      )}
      <p className="text-13 text-ink-3">
        SHA-256 일치는 파일의 동일성을 확인합니다. 코드의 안전성이나 게시자의
        신뢰성을 보증하지 않습니다. 비밀정보·Git 메타데이터·Terraform 캐시는
        기존 정책에 따라 제외됩니다.
      </p>
    </section>
  );
}

export function ModuleIntegrity({
  owner,
  name,
  version,
}: {
  owner: string;
  name: string;
  version?: string | null;
}) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [files, setFiles] =
    useState<components["schemas"]["IntegrityFile"][]>();
  const [fileQ, setFileQ] = useState("");
  const params = {
    path: { owner, name },
    query: { version: version || undefined },
  };
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}/integrity", {
          params,
          signal,
        }),
      ),
    `integrity:${owner}/${name}:${version}`,
  );
  return (
    <div>
      <IntegritySummary info={r.data} />
      <div className="mb-5 flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy}
          className={buttonVariants({ variant: "secondary", size: "sm" })}
          onClick={async () => {
            setBusy(true);
            setMessage("");
            try {
              await unwrap(
                api.POST("/api/repositories/{owner}/{name}/integrity/verify", {
                  params,
                }),
              );
              setMessage("무결성 검증 완료");
            } catch (e) {
              setMessage(e instanceof Error ? e.message : "무결성 검증 실패");
            } finally {
              r.retry();
              setBusy(false);
            }
          }}
        >
          {busy ? "검증 중…" : "무결성 다시 검사"}
        </button>
        <button
          type="button"
          className={buttonVariants({ variant: "secondary", size: "sm" })}
          onClick={async () => {
            try {
              setFiles(
                await unwrap(
                  api.GET("/api/repositories/{owner}/{name}/integrity/files", {
                    params,
                  }),
                ),
              );
            } catch {
              setMessage("파일별 해시를 읽지 못했습니다.");
            }
          }}
        >
          파일별 해시 확인
        </button>
      </div>
      {(message || r.error) && (
        <p role="status" className="mb-4 text-sm">
          {message || r.error}
        </p>
      )}
      {files && (
        <details open className="mb-5 rounded-r10 border border-line bg-surface p-3">
          <summary className="cursor-pointer text-14 font-semibold">파일별 SHA-256 ({files.length})</summary>
          <input aria-label="파일 경로 검색" placeholder="파일 경로 검색" value={fileQ} onChange={(e) => setFileQ(e.target.value)} className="mt-3 h-ctl-md w-full rounded-r6 border border-line-strong bg-surface px-3 text-14" />
          <table className="mt-3 w-full text-13">
            <thead><tr><th className="py-1 text-left font-semibold text-ink-3">파일</th><th className="text-right font-semibold text-ink-3">크기</th><th className="text-right font-semibold text-ink-3">SHA-256</th><th className="text-right font-semibold text-ink-3">상태</th></tr></thead>
            <tbody className="block max-h-72 overflow-auto sm:table-row-group">
              {files.filter((f) => !fileQ || f.path.toLowerCase().includes(fileQ.toLowerCase())).map((f) => {
                // 상태는 서버가 알려 준 변경 파일 목록(mismatched_files)에서만 가린다. 검증 전이면 표시하지 않는다.
                const known = r.data?.integrity_status === "VERIFIED" || r.data?.integrity_status === "MISMATCH";
                const changed = r.data?.mismatched_files?.includes(f.path);
                return (
                  <tr key={f.path} className="border-t border-line">
                    <td className="break-all py-2 pr-2 font-mono text-12">{f.path}</td>
                    <td className="whitespace-nowrap pr-2 text-right tabular-nums text-ink-3">{f.size} bytes</td>
                    <td className="py-1 text-right"><HashChip value={f.sha256} head={6} tail={6} /></td>
                    <td className="whitespace-nowrap pl-2 text-right text-12 font-semibold">{!known ? "" : changed ? <span className="rounded-full bg-sev-critical-bg px-2 py-0.5 text-sev-critical-fg">변경됨</span> : <span className="rounded-full bg-ok-bg px-2 py-0.5 text-ok-fg">✓ 일치</span>}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </details>
      )}
    </div>
  );
}
