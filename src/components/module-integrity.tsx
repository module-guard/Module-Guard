"use client";
import { useState } from "react";
import { ChevronRight, ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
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
  const [copied, setCopied] = useState("");
  const hashes = (
      <dl className="space-y-2 text-sm">
        {[
          ["원본 Commit SHA", info?.source_commit_sha],
          ["Manifest SHA-256", info?.manifest_sha256],
          ["원본 tar.gz SHA-256", info?.snapshot_sha256],
          ["기본 다운로드 ZIP SHA-256", info?.zip_sha256],
        ].map(([label, value]) => (
          <div key={label}>
            <dt className="text-13 text-ink-3">{label}</dt>
            <dd className="break-all font-mono">
              {value || "아직 없음"}{" "}
              {value && (
                <button
                  type="button"
                  className="ml-2 text-brand-text"
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(value);
                      setCopied(label || "");
                    } catch {
                      setCopied("복사 실패");
                    }
                  }}
                >
                  복사
                </button>
              )}
            </dd>
          </div>
        ))}
        <div>
          <dt className="text-13 text-ink-3">마지막 검증</dt>
          <dd>
            {info?.verified_at
              ? new Date(info.verified_at).toLocaleString("ko-KR")
              : "미검증"}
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
      {copied && (
        <p role="status" className="text-xs">
          {copied === "복사 실패" ? copied : `${copied} 복사 완료`}
        </p>
      )}
      {!!info?.mismatched_files?.length && (
        <p role="alert">변경된 파일: {info.mismatched_files.join(", ")}</p>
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
      <div className="mb-5 flex flex-wrap gap-4 text-sm">
        <button
          type="button"
          disabled={busy}
          className="text-brand-text disabled:opacity-50"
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
          className="text-brand-text"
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
        <details open className="panel mb-5 p-4">
          <summary>파일별 SHA-256 ({files.length})</summary>
          <ul className="max-h-72 space-y-2 overflow-auto text-xs">
            {files.map((f) => (
              <li key={f.path}>
                <strong>{f.path}</strong> · {f.size} bytes
                <code className="block break-all">{f.sha256}</code>
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(f.sha256);
                      setMessage("파일 해시 복사 완료");
                    } catch {
                      setMessage("복사 실패");
                    }
                  }}
                >
                  복사
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
