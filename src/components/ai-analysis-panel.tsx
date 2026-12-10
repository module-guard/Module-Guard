"use client";

import { useEffect, useRef, useState } from "react";
import { apiBaseUrl } from "@/api/client";

type Risk = {
  risk_id: string;
  title: string;
  path: string[];
  source_file: string;
  line_start: number;
  line_end: number;
  finding_ids: string[];
  condition: string;
  reasoning: string;
  recommendation: string;
  evidence_status: string;
};

type Run = {
  id: string;
  status: string;
  model: string;
  provider?: string;
  report: {
    summary: string;
    analysis_mode?: string;
    rejected_count?: number;
    rejected_reasons?: Record<string, number>;
    risks: Risk[];
    events: string[];
    tool_calls: string[];
    limitations: string[];
  } | null;
};

const active = (status: string) =>
  ["RUNNING", "PENDING", "QUEUED"].includes(status);
const messages: Record<number, string> = {
  401: "로그인 후 AI 분석을 이용해 주세요.",
  403: "AI 분석 요청이 거부되었습니다. 로그인 상태와 요청 출처를 확인해 주세요.",
  404: "검사 또는 분석을 찾을 수 없습니다.",
  409: "요청이 충돌했습니다. 이력을 확인한 후 다시 시도해 주세요.",
  429: "AI 분석 사용 한도 또는 동시 실행 한도를 초과했습니다.",
  503: "현재 AI 분석을 실행할 수 없습니다. 나중에 다시 시도해 주세요.",
};

export function AiAnalysisHistory({
  scanId,
  onPathChange,
}: {
  scanId: string;
  onPathChange?: (paths: string[][]) => void;
}) {
  const [runs, setRuns] = useState<Run[]>([]);
  const [error, setError] = useState<string>();
  const [submitting, setSubmitting] = useState(false);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const inFlight = useRef(false);
  const base = `${apiBaseUrl}/api/scans/${encodeURIComponent(scanId)}/ai-analyses`;
  const storageKey = `ai-analysis-request:${scanId}`;
  const keyRef = useRef<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setRuns([]);
    setError(undefined);
    setHistoryLoaded(false);
    keyRef.current = null;
    fetch(base, {
      credentials: "include",
      cache: "no-store",
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok)
          throw new Error(
            messages[response.status] ?? "AI 분석 이력을 불러오지 못했습니다.",
          );
        const data: unknown = await response.json();
        if (!Array.isArray(data))
          throw new Error("AI 분석 이력 형식이 올바르지 않습니다.");
        setRuns(data as Run[]);
        setHistoryLoaded(true);
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(reason.message);
      });
    return () => controller.abort();
  }, [base]);

  const runningIds = runs
    .filter((run) => active(run.status))
    .map((run) => run.id)
    .sort()
    .join(",");
  useEffect(() => {
    if (!runningIds) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const updates = await Promise.all(
          runningIds.split(",").map(async (id) => {
            const response = await fetch(`${base}/${encodeURIComponent(id)}`, {
              credentials: "include",
              cache: "no-store",
              signal: controller.signal,
            });
            if (!response.ok)
              throw new Error(
                messages[response.status] ??
                  "AI 분석 상태를 불러오지 못했습니다. 다시 확인합니다.",
              );
            return (await response.json()) as Run;
          }),
        );
        if (!controller.signal.aborted) {
          setRuns((previous) =>
            previous.map(
              (run) => updates.find((update) => update.id === run.id) ?? run,
            ),
          );
          setError(undefined);
        }
      } catch (reason) {
        if (!controller.signal.aborted)
          setError(
            reason instanceof Error
              ? reason.message
              : "AI 분석 상태를 불러오지 못했습니다.",
          );
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 3000);
    };
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [base, runningIds]);

  const start = async () => {
    if (inFlight.current || runs.some((run) => active(run.status))) return;
    inFlight.current = true;
    setSubmitting(true);
    setError(undefined);
    let key = keyRef.current;
    try {
      key = key ?? sessionStorage.getItem(storageKey);
    } catch {
      /* storage may be disabled */
    }
    key = key ?? crypto.randomUUID();
    keyRef.current = key;
    try {
      sessionStorage.setItem(storageKey, key);
    } catch {
      /* retain it in memory */
    }
    try {
      const response = await fetch(base, {
        method: "POST",
        credentials: "include",
        cache: "no-store",
        headers: { "Idempotency-Key": key },
      });
      if (!response.ok) {
        if (response.status >= 400 && response.status < 500) {
          keyRef.current = null;
          try {
            sessionStorage.removeItem(storageKey);
          } catch {}
        }
        throw new Error(
          messages[response.status] ??
            "AI 분석 요청을 완료하지 못했습니다. 다시 시도해 주세요.",
        );
      }
      const result = (await response.json()) as {
        id?: string;
        status?: string;
      };
      if (!result.id)
        throw new Error(
          "요청 결과를 확인하지 못했습니다. 같은 요청으로 다시 시도해 주세요.",
        );
      setRuns((previous) => [
        {
          id: result.id!,
          status: result.status ?? "RUNNING",
          model: "",
          report: null,
        },
        ...previous.filter((run) => run.id !== result.id),
      ]);
      keyRef.current = null;
      try {
        sessionStorage.removeItem(storageKey);
      } catch {}
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "연결을 확인하고 다시 시도해 주세요.",
      );
    } finally {
      inFlight.current = false;
      setSubmitting(false);
    }
  };
  return (
    <AiAnalysisPanel
      runs={runs}
      error={error}
      onStart={start}
      pending={
        !historyLoaded || submitting || runs.some((run) => active(run.status))
      }
      onPathChange={onPathChange}
    />
  );
}

/** Presentation only: the host must fetch authorized history and provide a start handler. */
export function AiAnalysisPanel({
  runs,
  onStart,
  pending = false,
  error,
  onPathChange,
}: {
  runs: Run[];
  onStart?: () => void;
  pending?: boolean;
  error?: string;
  onPathChange?: (paths: string[][]) => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const run = runs.find((item) => item.id === selected) ?? runs[0];
  useEffect(() => {
    onPathChange?.(run?.report?.risks.map((risk) => risk.path) ?? []);
  }, [run, onPathChange]);
  return (
    <section aria-label="AI 보안 분석" className="space-y-4 rounded border p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">AI 보안 분석</h2>
        <button
          type="button"
          disabled={!onStart || pending}
          onClick={onStart}
          className="rounded border px-3 py-2 disabled:opacity-50"
        >
          {pending ? "분석 중" : "AI 분석 시작"}
        </button>
      </div>
      {!onStart && <p>AI 분석 실행을 준비 중입니다.</p>}
      {error && <p role="alert">{error}</p>}
      {runs.length === 0 && <p>분석 이력이 없습니다.</p>}
      {runs.length > 0 && (
        <label>
          분석 이력{" "}
          <select
            aria-label="분석 이력"
            value={run?.id ?? ""}
            onChange={(event) => setSelected(event.target.value)}
            className="max-w-full rounded border p-2"
          >
            {runs.map((item) => (
              <option key={item.id} value={item.id}>
                {item.status} · {item.model} · {item.id.slice(0, 8)}
              </option>
            ))}
          </select>
        </label>
      )}
      {run && (
        <p role="status">
          상태: {run.status}
          {run.status === "FAILED"
            ? " · 분석에 실패했습니다."
            : run.status === "CANCELLED"
              ? " · 분석이 취소되었습니다."
              : run.status === "TIMED_OUT"
                ? " · 분석 시간이 초과되었습니다."
                : run.status === "UNKNOWN"
                  ? " · 실행 상태를 확인할 수 없습니다. 자동으로 재실행하지 않습니다."
                  : ""}
        </p>
      )}
      {run?.report && (
        <div className="space-y-3">
          <p>
            실행 방식:{" "}
            {run.report.analysis_mode ??
              (run.provider === "mock" ? "MOCK" : "확인되지 않음")}
          </p>
          <p>{run.report.summary}</p>
          {run.report.rejected_count !== undefined && (
            <p>근거 검증에서 제외된 위험: {run.report.rejected_count}건</p>
          )}
          {run.report.rejected_reasons &&
            Object.entries(run.report.rejected_reasons).map(
              ([reason, count]) => (
                <p key={reason}>
                  제외 사유: {reason} · {count}건
                </p>
              ),
            )}
          <p>분석 단계: {run.report.events.join(" → ")}</p>
          <p>도구: {run.report.tool_calls.join(", ") || "없음"}</p>
          <p>근거 검증은 취약점의 존재를 확정하지 않습니다.</p>
          {run.report.risks.map((risk) => (
            <details key={risk.risk_id} className="rounded border p-3">
              <summary className="cursor-pointer font-medium">
                {risk.title} · {risk.evidence_status}
              </summary>
              <p>경로: {risk.path.join(" → ")}</p>
              <p>
                코드: {risk.source_file}:{risk.line_start}–{risk.line_end}
              </p>
              <p>Checkov 탐지: {risk.finding_ids.join(", ")}</p>
              <p>조건: {risk.condition}</p>
              <p>AI 추론: {risk.reasoning}</p>
              <p>권고: {risk.recommendation}</p>
            </details>
          ))}
          {run.report.limitations.map((text) => (
            <p key={text}>{text}</p>
          ))}
        </div>
      )}
    </section>
  );
}
