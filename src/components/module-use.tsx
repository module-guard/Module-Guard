"use client";
import { saveVerifiedDownload } from "@/lib/integrity";
import { useEffect, useMemo, useState } from "react";
import { Check, Code2, Copy, Download, Search } from "lucide-react";
import { groupByPrefix } from "@/lib/aggregate";
import { Segmented } from "./ui/segmented";
import { api, ApiError, unwrap } from "@/api/client";
import type { components } from "@/api/generated/schema";
import { Alert } from "./ui/alert";
import { Drawer } from "./ui/drawer";
import { Button } from "./ui/button";
type Detail = components["schemas"]["RepositoryDetail"];
type Version = components["schemas"]["VersionDetail"];
type Preview = components["schemas"]["UsagePreview"];
type Variable = {
  name: string;
  type?: string | null;
  default?: string | null;
  required?: boolean;
  description?: string | null;
  sensitive?: boolean;
};
type Values = Record<string, string | boolean>;
type Problem = { variable?: string; text: string };

// 서버(app/usage/hcl.py)와 같은 기준: string·number·bool 말고는 JSON으로 받는다.
function kindOf(type?: string | null) {
  const head = (type || "").trim();
  return head === "string" || head === "number" || head === "bool"
    ? head
    : "json";
}
const placeholder = (type?: string | null) =>
  /^(map|object)\b/.test((type || "").trim())
    ? '{"key": "value"}'
    : /^(list|set|tuple)\b/.test((type || "").trim())
      ? '["a", "b"]'
      : "JSON 값";

function Field({
  variable,
  value,
  problem,
  passed,
  onChange,
  onPass,
}: {
  variable: Variable;
  value: string | boolean | undefined;
  problem?: string;
  passed: boolean;
  onChange: (value: string | boolean | undefined) => void;
  onPass: (pass: boolean) => void;
}) {
  const id = `use-${variable.name}`;
  const kind = kindOf(variable.type);
  const text = typeof value === "string" ? value : "";
  return (
    <div>
      <label
        className="label flex flex-wrap items-baseline gap-x-2"
        htmlFor={id}
      >
        <span className="font-mono text-[13px] text-ink">{variable.name}</span>
        <span className="ml-2 font-mono text-12 font-normal text-ink-3">
          {variable.type || "any"}
        </span>
        {variable.required && (
          <span className="ml-2 text-12 font-semibold text-brand-text">
            필수
          </span>
        )}
      </label>
      {variable.description && (
        <p className="mb-1.5 text-xs text-ink-3">{variable.description}</p>
      )}
      {variable.sensitive ? (
        // 민감한 값은 폼으로 받지 않는다. 코드에는 var.<이름>만 들어간다.
        <div
          id={id}
          className="rounded-r10 border border-line bg-canvas px-3 py-2.5 text-13 text-ink-2"
        >
          <p>
            민감한 값이라 여기에 입력하지 않습니다. 실행할 때 환경 변수로
            넣으세요.
          </p>
          <code className="mt-1 block break-all font-mono text-[12px] text-ink">
            export TF_VAR_{variable.name}=…
          </code>
          {!variable.required && (
            <label className="mt-2 flex items-center gap-2">
              <input
                type="checkbox"
                checked={passed}
                onChange={(e) => onPass(e.target.checked)}
              />
              이 값을 직접 넣겠습니다 (기본값 대신)
            </label>
          )}
        </div>
      ) : kind === "bool" ? (
        <select
          id={id}
          className="input"
          value={value === undefined ? "" : String(value)}
          onChange={(e) =>
            onChange(
              e.target.value === "" ? undefined : e.target.value === "true",
            )
          }
        >
          <option value="">
            {variable.required ? "선택…" : `기본값 사용 (${variable.default})`}
          </option>
          <option value="true">true</option>
          <option value="false">false</option>
        </select>
      ) : kind === "json" ? (
        <textarea
          id={id}
          className="input min-h-[72px] py-2 font-mono text-[13px]"
          spellCheck={false}
          placeholder={placeholder(variable.type)}
          value={text}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input
          id={id}
          className="input"
          inputMode={kind === "number" ? "decimal" : undefined}
          spellCheck={false}
          autoComplete="off"
          value={text}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {!variable.sensitive && !variable.required && kind !== "bool" && (
        <p className="mt-1 break-all font-mono text-12 text-ink-3">
          기본값: {variable.default ?? "null"}
        </p>
      )}
      {kind === "json" && !variable.sensitive && (
        <p className="mt-1 text-12 text-ink-3">
          JSON으로 입력합니다. 값은 코드가 아니라 데이터로만 들어갑니다.
        </p>
      )}
      {problem && (
        <p role="alert" className="mt-1 text-xs text-sev-critical-fg">
          {problem}
        </p>
      )}
    </div>
  );
}

function CodeBlock({ name, code }: { name: string; code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <figure className="overflow-hidden rounded-r10 bg-code-bg">
      <figcaption className="flex items-center justify-between border-b border-white/10 px-4 py-2">
        <span className="font-mono text-12 text-code-text/70">{name}</span>
        <button
          type="button"
          className="flex items-center gap-1 text-12 font-semibold text-code-text/80 hover:text-white"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(code);
              setCopied(true);
              setTimeout(() => setCopied(false), 1500);
            } catch {
              setCopied(false);
            }
          }}
        >
          {copied ? <Check size={14} /> : <Copy size={14} />}
          {copied ? "복사됨" : `${name} 복사`}
        </button>
      </figcaption>
      <pre
        aria-label={name}
        className="overflow-x-auto p-4 font-mono text-12 leading-relaxed text-code-text"
      >
        {code}
      </pre>
    </figure>
  );
}

export function ModuleUse({
  detail,
  version,
  onOpenIntegrity,
}: {
  detail: Detail;
  version: Version;
  onOpenIntegrity?: () => void;
}) {
  const variables = useMemo(
    () => ((version.variables || []) as Variable[]).filter((v) => v.name),
    [version.variables],
  );
  const required = variables.filter((v) => v.required);
  const optional = variables.filter((v) => !v.required);
  const [values, setValues] = useState<Values>({});
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<"all" | "required" | "filled">("all");
  const [passed, setPassed] = useState<string[]>([]);
  const [preview, setPreview] = useState<Preview>();
  const [problem, setProblem] = useState<Problem>();
  const [busy, setBusy] = useState(false);
  const [sheet, setSheet] = useState(false);
  const [downloadState, setDownloadState] = useState("");
  const [zipHash, setZipHash] = useState("");
  const path = { owner: detail.owner, name: detail.name };
  // 빈 칸은 보내지 않는다(기본값 사용).
  const body = useMemo(
    () => ({
      version: version.version || undefined,
      values: Object.fromEntries(
        Object.entries(values).filter(
          ([, value]) => typeof value === "boolean" || value.trim() !== "",
        ),
      ),
      pass_sensitive: passed,
    }),
    [values, passed, version.version],
  );
  const explain = (e: unknown, fallback: string): Problem => ({
    variable:
      e instanceof ApiError
        ? ((e.details as { variable?: string } | undefined)?.variable ??
          undefined)
        : undefined,
    text: e instanceof ApiError ? e.message : fallback,
  });

  useEffect(() => {
    const controller = new AbortController();
    // 입력이 멈춘 뒤에 한 번만 다시 만든다.
    const timer = setTimeout(
      async () => {
        try {
          const next = await unwrap(
            api.POST("/api/repositories/{owner}/{name}/usage", {
              signal: controller.signal,
              params: { path },
              body,
            }),
          );
          if (controller.signal.aborted) return;
          setPreview(next);
          setProblem(undefined);
        } catch (e) {
          if (!controller.signal.aborted)
            setProblem(explain(e, "코드를 만들지 못했습니다."));
        }
      },
      preview ? 400 : 0,
    );
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [body, detail.owner, detail.name]);

  const isFilled = (v: Variable) => values[v.name] !== undefined && (typeof values[v.name] === "boolean" || String(values[v.name]).trim() !== "");
  const fillable = required.filter((v) => !v.sensitive);
  const filledRequired = fillable.filter(isFilled).length;
  const filledCount = variables.filter(isFilled).length;
  const matches = (v: Variable) =>
    (mode === "all" || (mode === "required" ? v.required : isFilled(v))) &&
    (!q || `${v.name} ${v.description ?? ""}`.toLowerCase().includes(q.toLowerCase()));
  const shownRequired = required.filter(matches);
  const shownOptional = optional.filter(matches);
  const shown = [...shownRequired, ...shownOptional];
  // 이름 접두어(예: vpc_, subnet_)를 3개 이상 공유하면 한 묶음으로 만든다. 나머지는 "고급 설정".
  const { groups: named, rest } = groupByPrefix(shownOptional);
  const groups = [...named, ...(rest.length ? [["고급 설정", rest] as [string, Variable[]]] : [])];

  const field = (variable: Variable) => (
    <Field
      key={variable.name}
      variable={variable}
      value={values[variable.name]}
      problem={problem?.variable === variable.name ? problem.text : undefined}
      passed={passed.includes(variable.name)}
      onChange={(value) =>
        setValues((current) => {
          const next = { ...current };
          if (value === undefined) delete next[variable.name];
          else next[variable.name] = value;
          return next;
        })
      }
      onPass={(pass) =>
        setPassed((current) =>
          pass
            ? [...current, variable.name]
            : current.filter((name) => name !== variable.name),
        )
      }
    />
  );

  async function download() {
    setBusy(true);
    setDownloadState("다운로드 파일 검증 중");
    setZipHash("");
    try {
      const integrity = await unwrap(
        api.GET("/api/repositories/{owner}/{name}/integrity", {
          params: { path, query: { version: body.version } },
        }),
      );
      if (!integrity.download_allowed)
        throw new Error("무결성 검증 실패 — 다운로드 차단");
      const prepared = await unwrap(
        api.POST("/api/repositories/{owner}/{name}/download/prepare", {
          params: { path },
          body,
        }),
      );
      const { data, response } = await api.POST(
        "/api/repositories/{owner}/{name}/download",
        {
          params: { path },
          body: { ...body, artifact_id: prepared.artifact_id },
          parseAs: "blob",
        },
      );
      if (!data) throw new ApiError(0, "내려받지 못했습니다.");
      // 파일 이름은 서버가 안전한 글자로만 만들어 준 것을 쓴다.
      const named = /filename="([A-Za-z0-9_.-]+)"/.exec(
        response.headers.get("content-disposition") || "",
      );
      await saveVerifiedDownload(
        data as Blob,
        prepared.zip_sha256,
        named?.[1] || preview?.filename || "module.zip",
      );
      setZipHash(prepared.zip_sha256);
      setDownloadState("무결성 검증 완료");
      setProblem(undefined);
    } catch (e) {
      setDownloadState(e instanceof Error ? e.message : "무결성 검증 실패");
      setProblem(explain(e, "무결성 검증 실패"));
    } finally {
      setBusy(false);
    }
  }

  const panel = (sticky: boolean) => {
    // 모바일 본문에서는 코드·내려받기 버튼을 시트와 하단 바에 맡기되, 오류·내려받기 검증 결과는 항상 보인다.
    const hide = sticky ? "max-lg:hidden" : "";
    return (
    <section
        aria-label="사용 코드"
        className={sticky ? "space-y-4 lg:sticky lg:top-20 lg:self-start" : "space-y-4"}
      >
        {problem && !problem.variable && (
          <p role="alert" className="rounded-r10 bg-sev-critical-bg px-4 py-3 text-sev-critical-fg">
            {problem.text}
          </p>
        )}
        {preview ? (
          <>
            {preview.missing_required.length > 0 && (
              <p
                role="status"
                className={`rounded-r10 bg-sev-medium-bg px-4 py-3 text-sev-medium-fg ${hide}`}
              >
                필수 값 {preview.missing_required.length}개가 비어 있습니다:{" "}
                <span className="font-mono text-[12px]">
                  {preview.missing_required.join(", ")}
                </span>
                . 채우기 전에는 <code>terraform validate</code>가 통과하지
                않습니다.
              </p>
            )}
            <div className={`space-y-4 ${hide}`}>
            <CodeBlock name="main.tf" code={preview.main_tf} />
            {preview.variables_tf && (
              <>
                <CodeBlock name="variables.tf" code={preview.variables_tf} />
                <p className="text-xs text-ink-2">
                  민감한 값 {preview.sensitive.length}개는 코드에 쓰지 않고{" "}
                  {preview.sensitive.map((name) => (
                    <code key={name} className="mr-1 font-mono text-[12px]">
                      TF_VAR_{name}
                    </code>
                  ))}
                  환경 변수로 넣습니다.
                </p>
              </>
            )}
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <p className={`text-xs text-ink-3 ${hide}`}>
                일반 변수로 생성한 파일은 검증용 ZIP에 보관됩니다. 비밀값은
                입력하지 마세요.
              </p>
              {downloadState && (
                <Alert
                  className="w-full"
                  tone={busy ? "info" : zipHash ? "ok" : "danger"}
                  title={downloadState}
                >
                  {!busy && !zipHash && onOpenIntegrity && (
                    <button type="button" onClick={onOpenIntegrity} className="mt-2 inline-flex h-ctl-sm items-center rounded-r6 border border-current px-3 text-13 font-semibold">
                      무결성 상세 열기
                    </button>
                  )}
                  {busy && <span className="mt-1 block h-2 overflow-hidden rounded-full bg-line"><i className="block h-full w-1/3 animate-pulse rounded-full bg-brand" /></span>}
                  {!busy && zipHash && "서버가 기록한 해시와 내려받은 ZIP의 SHA-256이 일치합니다."}
                </Alert>
              )}
              {zipHash && (
                <p className="break-all text-13">
                  최종 ZIP SHA-256: <code>{zipHash}</code>{" "}
                  <button
                    type="button"
                    className="font-semibold text-brand-text"
                    onClick={() =>
                      navigator.clipboard
                        .writeText(zipHash)
                        .catch(() => setDownloadState("복사 실패"))
                    }
                  >
                    복사
                  </button>
                </p>
              )}
              <Button type="button" className={hide} disabled={busy} onClick={download}>
                <Download size={15} />
                {busy ? "만드는 중…" : "zip 내려받기"}
              </Button>
              <span className={`text-xs text-ink-3 ${hide}`}>
                {preview.filename} · <code>modules/</code>에 모듈 파일(
                {preview.version}), 루트에 위 코드
              </span>
            </div>
            <p className={`text-xs text-ink-3 ${hide}`}>
              압축을 풀고 그 폴더에서 <code>terraform init</code>을 실행하면
              됩니다. 생성된 파일은 무결성 검증용 ZIP에 보관됩니다.
            </p>
            {preview.git_source && (
              <div className={`rounded-r10 border border-line bg-canvas px-4 py-3 text-13 text-ink-2 ${hide}`}>
                <p>
                  내려받지 않고 GitHub에서 바로 쓰려면 <code>source</code>를
                  이렇게 바꿉니다(검사한 커밋에 고정).
                </p>
                <code className="mt-1 block break-all font-mono text-[12px] text-ink">
                  source = &quot;{preview.git_source}&quot;
                </code>
              </div>
            )}
          </>
        ) : (
          !problem && <p className="text-ink-3">코드를 만드는 중…</p>
        )}
      </section>
    );
  };

  return (
    <div className="grid gap-6 pb-20 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:pb-0">
      <form
        aria-label="변수 입력"
        className="space-y-4"
        onSubmit={(e) => e.preventDefault()}
      >
        <p className="text-14 text-ink-2">변수를 채우면 바로 쓸 main.tf와 zip이 만들어집니다.</p>
        {variables.length === 0 && (
          <p className="text-ink-3">
            {version.variables
              ? "이 모듈은 입력 변수가 없습니다."
              : "변수 정보를 읽지 못해 폼을 만들 수 없습니다. 코드는 그대로 쓸 수 있습니다."}
          </p>
        )}
        {variables.length > 6 && (
          <div className="flex flex-wrap items-center gap-2">
            <label className="relative min-w-0 flex-[1_1_14rem]">
              <Search size={16} aria-hidden className="pointer-events-none absolute left-3 top-3 text-ink-3" />
              <input
                aria-label="변수 검색"
                className="h-ctl-md w-full rounded-r6 border border-line-strong bg-surface pl-9 pr-3 text-14 placeholder:text-ink-3 focus-visible:border-brand focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/30"
                placeholder={`변수 ${variables.length}개 검색`}
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </label>
            <Segmented
              label="변수 필터"
              value={mode}
              onChange={setMode}
              options={[
                { value: "all", label: `전체 ${variables.length}` },
                { value: "required", label: `필수 ${required.length}` },
                { value: "filled", label: `입력한 것만 ${filledCount}` },
              ]}
            />
          </div>
        )}
        {fillable.length > 0 && (
          <div>
            <div className="flex justify-between text-13 text-ink-2">
              <span>필수 입력 진행률</span>
              <span className="tabular-nums">{filledRequired} / {fillable.length}</span>
            </div>
            <div role="progressbar" aria-label="필수 입력 진행률" aria-valuemin={0} aria-valuemax={fillable.length} aria-valuenow={filledRequired} className="mt-1 h-2 overflow-hidden rounded-full bg-line">
              <div className="h-full rounded-full bg-brand" style={{ width: `${(filledRequired / fillable.length) * 100}%` }} />
            </div>
          </div>
        )}
        {shown.length === 0 && variables.length > 0 && (
          <p className="text-13 text-ink-3">조건에 맞는 변수가 없습니다.</p>
        )}
        {shownRequired.map(field)}
        {groups.map(([label, items]) => (
          <details
            key={label}
            className="rounded-r10 border border-line bg-surface"
            open={(shownRequired.length === 0 && groups.length === 1) || !!q}
          >
            <summary className="cursor-pointer px-4 py-3 text-14 font-semibold">
              {label}{" "}
              <span className="font-normal text-ink-3">
                {label === "고급 설정" ? `(기본값이 있는 변수 ${items.length}개)` : `${items.length}개`}
              </span>
            </summary>
            <div className="space-y-5 border-t border-line p-4">{items.map(field)}</div>
          </details>
        ))}
      </form>
      {panel(true)}
      {/* 모바일: 하단 고정 바. 코드 미리보기는 시트로 열고 zip 은 바로 내려받는다. */}
      <div className="fixed inset-x-0 bottom-0 z-30 flex gap-3 border-t border-line bg-surface p-3 lg:hidden">
        <Button type="button" variant="secondary" className="flex-1" onClick={() => setSheet(true)}>
          <Code2 aria-hidden /> 코드 미리보기
        </Button>
        <Button type="button" disabled={busy || !preview} onClick={download}>
          <Download aria-hidden /> zip
        </Button>
      </div>
      <Drawer open={sheet} onOpenChange={setSheet} title="코드 미리보기" desc="입력한 값으로 만들어진 main.tf 와 variables.tf">
        {sheet && panel(false)}
      </Drawer>
    </div>
  );
}
