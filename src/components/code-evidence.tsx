"use client";
import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import { State } from "./live-shared";
import { cn } from "@/lib/utils";

/** 서버가 줄을 주지 못한 이유를 그대로 말한다. 코드를 대신 지어내지 않는다. */
const reasons: Record<string, string> = {
  no_location: "이 근거에는 파일·줄 위치가 없어 코드를 보여 줄 수 없습니다.",
  entity_not_found: "이 주소의 선언을 이 검사에서 찾지 못했습니다.",
  no_snapshot: "이 버전에는 저장된 소스가 없어 코드를 보여 줄 수 없습니다.",
  integrity_mismatch: "저장된 소스가 기록된 해시와 달라 코드를 표시하지 않습니다. 무결성 상세에서 확인하세요.",
  integrity_unverified: "저장된 소스를 검증할 수 없어 코드를 표시하지 않습니다.",
  snapshot_unreadable: "저장된 소스를 읽지 못했습니다.",
  file_not_in_snapshot: "이 파일은 저장된 소스에 없습니다. 비밀이 들어 있을 수 있는 파일 등은 저장하지 않습니다.",
  file_too_large: "파일이 커서 발췌하지 않습니다.",
  not_text: "텍스트 파일이 아니어서 보여 주지 않습니다.",
  line_out_of_range: "기록된 줄 번호가 파일 길이를 넘어 코드를 보여 줄 수 없습니다.",
};

export type EvidenceTarget = { file?: string | null; line?: number | null; end?: number | null; address?: string | null };

/**
 * 탐지가 가리키는 위치의 실제 저장 소스 몇 줄. 줄은 서버가 검증한 스냅샷에서 읽고, 비밀로 보이는 값은
 * 서버에서 ••••로 가려 온다. 위치를 바꾸는 단계(주소)가 있으면 칩으로 고른다.
 */
export function CodeEvidence({ scanId, target, steps = [] }: { scanId: string; target: EvidenceTarget; steps?: { address?: string | null; type?: string | null }[] }) {
  const [picked, setPicked] = useState("");
  const [copied, setCopied] = useState(false);
  const addresses = [...new Set(steps.map((s) => s.address).filter((a): a is string => !!a))].slice(0, 8);
  const byAddress = picked !== "";
  const hasPlace = byAddress || (!!target.file && !!target.line);
  const r = useApi(
    (signal) =>
      hasPlace
        ? unwrap(
            api.GET("/api/scans/{scan_id}/source-excerpt", {
              signal,
              params: {
                path: { scan_id: scanId },
                query: byAddress
                  ? { address: picked }
                  : { file: target.file ?? undefined, line: target.line ?? undefined, end_line: target.end ?? undefined },
              },
            }),
          )
        : Promise.resolve(null),
    JSON.stringify([scanId, picked, target.file, target.line, target.end]),
  );
  const data = r.data;
  const header = data?.file ? `${data.file}${data.highlight_start ? `:${data.highlight_start}` : ""}` : target.file ? `${target.file.replace(/^\//, "")}${target.line ? `:${target.line}` : ""}` : "위치 미확인";
  const label = picked || target.address || null;
  return (
    <section aria-label="소스 코드 근거" className="min-w-0 space-y-2">
      {addresses.length > 0 && (
        <div role="group" aria-label="근거 위치 선택" className="flex flex-wrap items-center gap-2 text-13 text-ink-3">
          <span>근거 위치</span>
          <button type="button" aria-pressed={!byAddress} onClick={() => setPicked("")} className={chip(!byAddress)}>탐지 위치</button>
          {addresses.map((a) => (
            <button key={a} type="button" aria-pressed={picked === a} onClick={() => setPicked(a)} className={cn(chip(picked === a), "font-mono")}>{a}</button>
          ))}
        </div>
      )}
      {!hasPlace ? (
        <p role="status" className="rounded-r10 border border-line bg-surface px-4 py-3 text-13 text-ink-2">{reasons.no_location}</p>
      ) : !data ? (
        <State {...r} />
      ) : !data.available ? (
        <p role="status" className="rounded-r10 border border-line bg-surface px-4 py-3 text-13 text-ink-2">
          {data.reason ? (reasons[data.reason] ?? "코드를 보여 줄 수 없습니다.") : "코드를 보여 줄 수 없습니다."}
        </p>
      ) : (
        <div className="overflow-hidden rounded-r10 bg-code-bg text-code-text">
          <div className="flex items-center justify-between gap-3 border-b border-white/10 px-4 py-2 font-mono text-12 text-code-text/70">
            <span className="min-w-0 truncate">{header}{label ? ` · ${label}` : ""}{data.version ? ` · ${data.version}` : ""}</span>
            <button
              type="button"
              aria-label="코드 복사"
              onClick={async () => {
                await navigator.clipboard.writeText((data.lines ?? []).map((l) => l.text).join("\n")).catch(() => undefined);
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              }}
              className="shrink-0 text-code-text/70 hover:text-code-text"
            >
              {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
            </button>
          </div>
          <pre className="max-h-80 overflow-auto py-2 font-mono text-12 leading-5">
            {(data.lines ?? []).map((l) => (
              <div key={l.number} className={cn("flex gap-3 px-4", l.highlighted && "bg-white/10")} data-highlighted={l.highlighted ? "true" : undefined}>
                <span aria-hidden className="w-8 shrink-0 select-none text-right text-code-text/40">{l.number}</span>
                <code className="whitespace-pre-wrap break-all">{l.text || " "}{l.highlighted ? <span aria-hidden className="select-none text-code-text/40">   ← 근거</span> : null}</code>
                {l.masked && <span className="sr-only"> (비밀로 보이는 값은 가렸습니다)</span>}
              </div>
            ))}
          </pre>
          <p className="border-t border-white/10 px-4 py-2 text-12 text-code-text/60">
            저장된 소스 스냅샷의 실제 줄입니다{(data.lines ?? []).some((l) => l.masked) ? " · 비밀로 보이는 값은 ••••로 가렸습니다" : ""}{data.truncated ? " · 인용된 범위가 길어 앞부분만 보여 줍니다" : ""}.
          </p>
        </div>
      )}
    </section>
  );
}

function chip(on: boolean) {
  return cn(
    "inline-flex h-ctl-sm items-center rounded-full border px-3 text-12",
    on ? "border-brand bg-brand-soft font-semibold text-brand-text" : "border-line-strong bg-surface text-ink-2 hover:border-brand",
  );
}
