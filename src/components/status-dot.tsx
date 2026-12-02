"use client";
import { useEffect, useRef, useState } from "react";
import { CircleCheck, CircleAlert } from "lucide-react";
import { api, unwrap } from "@/api/client";
import type { components } from "@/api/generated/schema";
import { describe, toneClass } from "@/lib/labels";
import { cn } from "@/lib/utils";
type Health = components["schemas"]["HealthResponse"];
type State = { health?: Health; down?: boolean };
export function StatusDot() {
  const [state, setState] = useState<State>({});
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    async function check() {
      try {
        const health = await unwrap(
          api.GET("/api/health", { signal: controller.signal }),
        );
        setState({ health });
      } catch {
        if (!controller.signal.aborted) setState({ down: true });
      }
    }
    void check();
    const timer = setInterval(check, 30000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, []);
  // 바깥을 누르거나 Escape 를 누르면 닫는다.
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);
  const { health, down } = state;
  const ok = health?.status === "ok";
  const text = down ? "연결 끊김" : health && !ok ? "점검 필요" : ok ? "시스템 정상" : "확인 중";
  const rows: [string, string][] = down
    ? []
    : health
      ? [
          ["API", "Connected"],
          ["DB", health.database],
          ["Checkov", health.checkov],
          ["분석 엔진", health.static_analysis || "available"],
        ]
      : [];
  return (
    <span ref={box} className="relative">
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`시스템 상태: ${text}`}
        onClick={() => setOpen(!open)}
        className="flex h-ctl-sm items-center gap-2 whitespace-nowrap rounded-r6 px-2 text-13 text-ink-2 hover:bg-canvas"
      >
        <span
          className={cn(
            "h-2 w-2 rounded-full",
            down || (health && !ok)
              ? "bg-sev-critical"
              : ok
                ? "bg-ok"
                : "bg-line-strong",
          )}
        />
        {/* 모바일에서는 "시스템"을 뺀 짧은 라벨 */}
        <span className="sm:hidden">{text.replace("시스템 ", "")}</span>
        <span className="max-sm:hidden">{text}</span>
      </button>
      {open && (
        <div role="dialog" aria-label="시스템 상태" className="absolute right-0 top-full z-50 mt-2 w-64 rounded-r10 border border-line bg-surface p-4 shadow-lg">
          <h2 className="text-14 font-semibold text-ink">시스템 상태</h2>
          {down ? (
            <p className="mt-2 text-13 text-ink-2">백엔드에 연결할 수 없습니다. 잠시 뒤 다시 확인합니다.</p>
          ) : !rows.length ? (
            <p className="mt-2 text-13 text-ink-2">시스템 상태 확인 중…</p>
          ) : (
            <dl className="mt-3 space-y-2 text-13">
              {rows.map(([name, value]) => {
                const { label, tone } = describe(value);
                const bad = tone === "red";
                return (
                  <div key={name} className="flex items-center justify-between gap-2">
                    <dt className="text-ink-2">{name}</dt>
                    <dd className={cn("inline-flex h-6 items-center gap-1 rounded-full border px-2 text-12 font-semibold", toneClass[tone])}>
                      {bad ? <CircleAlert size={12} aria-hidden /> : <CircleCheck size={12} aria-hidden />}
                      {label}
                    </dd>
                  </div>
                );
              })}
            </dl>
          )}
        </div>
      )}
    </span>
  );
}
