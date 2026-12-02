"use client";
import { useState } from "react";
import Link from "next/link";
import { api, unwrap } from "@/api/client";
import { FlaskConical } from "lucide-react";
import { Badge } from "./live-shared";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { SystemStatus } from "./system-status";
import { ScanResult } from "./scan-result";
import { TraceForm } from "./analysis-tabs";
export function DevelopmentTest() {
  const [source, setSource] = useState("");
  const [id, setId] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [checks, setChecks] = useState<Record<string, string>>({});
  async function start(demo = false) {
    setBusy(true);
    setError("");
    try {
      const result = demo
        ? await unwrap(api.POST("/api/dev/demo/correlation"))
        : await unwrap(api.POST("/api/scans", { body: { source } }));
      setId(result.scan_id);
      setChecks({});
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function check() {
    setChecks({});
    const params = { params: { path: { scan_id: id } } };
    const calls = {
      Scan: () => unwrap(api.GET("/api/scans/{scan_id}", params)),
      Findings: () => unwrap(api.GET("/api/scans/{scan_id}/findings", params)),
      Graph: () => unwrap(api.GET("/api/scans/{scan_id}/graph", params)),
      Dependencies: () =>
        unwrap(api.GET("/api/scans/{scan_id}/dependencies", params)),
      Flows: () => unwrap(api.GET("/api/scans/{scan_id}/flows", params)),
      Correlations: () =>
        unwrap(api.GET("/api/scans/{scan_id}/correlations", params)),
    };
    await Promise.all(
      Object.entries(calls).map(async ([name, call]) => {
        try {
          await call();
          setChecks((c) => ({ ...c, [name]: "성공" }));
        } catch (e) {
          setChecks((c) => ({ ...c, [name]: (e as Error).message }));
        }
      }),
    );
  }
  return (
    <>
      <p className="mb-4 flex items-center gap-2 text-13 text-ink-2">
        <span className="inline-flex h-6 items-center gap-1 rounded-full bg-brand-soft px-2 text-12 font-semibold text-brand-text"><FlaskConical size={14} aria-hidden />Dev only</span>
        개발 모드에서만 보이는 화면입니다.
      </p>
      <h1 className="text-32 font-bold">개발 검증 모드</h1>
      <p className="mt-2 text-14 text-ink-2">Fixture 시나리오로 화면을 검증합니다. 실제 GitHub 검사가 아닙니다.</p>
      <Alert className="my-4" tone="warning" title="개발 모드 · Fixture 시나리오는 실제 GitHub 검사가 아님">
        Checkov 입력은 고정 fixture입니다.
      </Alert>
      <SystemStatus />
      <div className="my-4 grid gap-4 lg:grid-cols-2">
        <Card title="저장소 검사" desc="terraform-aws-vpc 예제 주소 입력">
          <button
            className="mb-3 text-14 font-semibold text-brand-text hover:underline"
            onClick={() =>
              setSource(
                "https://github.com/terraform-aws-modules/terraform-aws-vpc",
              )
            }
          >
            terraform-aws-vpc 예제 주소 입력
          </button>
          <label className="label">
            저장소 주소
            <input
              className="input mt-2"
              value={source}
              onChange={(e) => setSource(e.target.value)}
            />
          </label>
          <div className="mt-4 flex flex-wrap gap-2">
            <Button disabled={busy || !source} onClick={() => start()}>
              검사 시작
            </Button>
            <Button variant="secondary" disabled={busy} onClick={() => start(true)}>
              상관 위험 데모 실행
            </Button>
          </div>
          {error && (
            <p role="alert" className="mt-3 text-sev-critical-fg">
              {error}
            </p>
          )}
        </Card>
        <Card title="검사 · API 결과" desc="검사 ID로 결과를 확인합니다.">
          <label className="label">
            검사 ID
            <input
              className="input mt-2"
              value={id}
              onChange={(e) => setId(e.target.value)}
            />
          </label>
          <div className="mt-4 flex flex-wrap items-center gap-3">
            <Button variant="secondary" disabled={!id} onClick={check}>
              API 결과 확인
            </Button>
            {id && (
              <Link className="text-14 font-semibold text-brand-text hover:underline" href={`/scans/${id}`}>
                검사 결과 페이지 열기 →
              </Link>
            )}
          </div>
          <div className="mt-3 flex flex-wrap gap-3">
            {Object.entries(checks).map(([k, v]) => (
              <span key={k}>
                {k} <Badge value={v} />
              </span>
            ))}
          </div>
        </Card>
      </div>
      {id && (
        <>
          <ScanResult key={id} id={id} />
          <TraceForm key={`trace:${id}`} id={id} />
        </>
      )}
    </>
  );
}
