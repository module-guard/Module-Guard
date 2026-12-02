"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { api, unwrap } from "@/api/client";
import { FlaskConical } from "lucide-react";
import { Button } from "./ui/button";
export function ScanModule() {
  const [source, setSource] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const router = useRouter();
  return (
    <div className="page-enter">
      <p className="mb-4 flex items-center gap-2 text-13 text-ink-2">
        <span className="inline-flex h-6 items-center gap-1 rounded-full bg-brand-soft px-2 text-12 font-semibold text-brand-text"><FlaskConical size={14} aria-hidden />Dev only</span>
        개발 모드에서만 보이는 화면입니다.
      </p>
      <h1 className="text-32 font-bold">새 검사</h1>
      <p className="mt-2 text-14 text-ink-2">로그인 없이 공개 GitHub 저장소를 바로 검사합니다. 결과는 모듈로 등록되지 않습니다.</p>
      <form
        className="mt-6 max-w-2xl rounded-r10 border border-line bg-surface p-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            const accepted = await unwrap(
              api.POST("/api/scans", { body: { source } }),
            );
            router.push(`/scans/${accepted.scan_id}`);
          } catch (e) {
            setError((e as Error).message);
            setBusy(false);
          }
        }}
      >
        <label className="label" htmlFor="repository">
          GitHub 저장소 주소
        </label>
        <div className="flex gap-2">
          <input
            id="repository"
            className="input"
            type="url"
            required
            placeholder="https://github.com/소유자/저장소 (공개 저장소)"
            value={source}
            onChange={(e) => setSource(e.target.value)}
          />
          <Button disabled={busy} type="submit" className="shrink-0">
            {busy ? "요청 중…" : "검사 시작"}
          </Button>
        </div>
        {error && (
          <p role="alert" className="mt-3 text-sev-critical-fg">
            {error}
          </p>
        )}
        <ul className="mt-4 flex flex-wrap gap-2" aria-label="분석 범위">
          {["보안 설정", "공급망 신뢰", "상관 위험"].map((x) => (
            <li
              key={x}
              className="rounded-full border border-line bg-surface px-3 py-1 text-13 text-ink-3"
            >
              {x}
            </li>
          ))}
        </ul>
      </form>
    </div>
  );
}
