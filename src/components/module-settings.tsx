"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { api, ApiError } from "@/api/client";
import type { components } from "@/api/generated/schema";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "./ui/dialog";
type Detail = components["schemas"]["RepositoryDetail"];
type Visibility = components["schemas"]["Visibility"];
const NAME = /^[a-z0-9][a-z0-9_-]{0,99}$/;
const message = (e: unknown, fallback: string) =>
  e instanceof ApiError ? e.message : fallback;

function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section
      aria-label={title}
      className="rounded-r10 border border-line bg-surface p-4"
    >
      <h2 className="text-16 font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Basics({ detail, reload }: { detail: Detail; reload: () => void }) {
  const router = useRouter();
  const [name, setName] = useState(detail.name);
  const [description, setDescription] = useState(detail.description || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const renamed = name !== detail.name;
  const changed = renamed || description !== (detail.description || "");
  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-24 font-bold">설정</h2>
          <p className="mt-1 text-14 text-ink-2">이름·설명·공개 여부를 바꾸고 모듈을 삭제합니다.</p>
        </div>
        <Button type="submit" form="settings-basics" disabled={busy || !changed || !NAME.test(name)}>
          {busy ? "저장 중…" : "저장"}
        </Button>
      </div>
    <Section title="이름과 설명">
      <form
        id="settings-basics"
        className="mt-4 space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            await api.PATCH("/api/repositories/{name}", {
              params: { path: { name: detail.name } },
              body: { ...(renamed ? { name } : {}), description },
            });
            if (renamed)
              router.replace(`/@${detail.owner}/${name}?tab=settings`);
            // 다시 불러오면 위쪽 제목 아래 설명이 바뀐 것으로 저장을 확인한다.
            else reload();
          } catch (e) {
            setError(message(e, "저장하지 못했습니다."));
          } finally {
            setBusy(false);
          }
        }}
      >
        <div>
          <label className="label" htmlFor="settings-name">
            이름
          </label>
          <input
            id="settings-name"
            className="input"
            required
            value={name}
            aria-describedby="settings-name-help"
            onChange={(e) => setName(e.target.value.toLowerCase())}
          />
          <p id="settings-name-help" className="mt-1 text-13 text-ink-3">
            {renamed
              ? `주소가 /@${detail.owner}/${NAME.test(name) ? name : "…"}(으)로 바뀌고, 이전 주소는 더 이상 열리지 않습니다.`
              : "영문 소문자, 숫자, -, _ 만 쓸 수 있습니다."}
          </p>
        </div>
        <div>
          <label className="label" htmlFor="settings-description">
            설명
          </label>
          <input
            id="settings-description"
            className="input"
            maxLength={500}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>
        {error && (
          <p role="alert" className="text-sev-critical-fg">
            {error}
          </p>
        )}
      </form>
    </Section>
    </>
  );
}

function VisibilitySetting({
  detail,
  reload,
}: {
  detail: Detail;
  reload: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const isPublic = detail.visibility === "PUBLIC";
  const next: Visibility = isPublic ? "PRIVATE" : "PUBLIC";
  return (
    <Section title="공개 여부">
      <p className="mt-2 text-ink-2">
        지금은 <strong>{isPublic ? "공개" : "비공개"}</strong>입니다.{" "}
        {isPublic
          ? "누구나 탐색에서 찾고 볼 수 있습니다."
          : "나만 볼 수 있고 탐색과 프로필에 나오지 않습니다."}
      </p>
      {isPublic && detail.fork_count > 0 && (
        <p className="mt-1 text-13 text-ink-3">
          비공개로 바꿔도 이미 가져간 {detail.fork_count}개의 사본은 그대로
          남습니다.
        </p>
      )}
      {error && (
        <p role="alert" className="mt-2 text-sev-critical-fg">
          {error}
        </p>
      )}
      <div className="mt-4 flex items-center gap-3">
        <button
          type="button"
          aria-pressed={isPublic}
          aria-label={isPublic ? "비공개로 바꾸기" : "공개로 바꾸기"}
          disabled={busy}
          className={`flex h-6 w-11 shrink-0 items-center rounded-full p-1 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 disabled:opacity-50 ${isPublic ? "justify-end bg-brand" : "justify-start bg-line-strong"}`}
          onClick={async () => {
            setBusy(true);
            setError("");
            try {
              await api.PATCH("/api/repositories/{name}", {
                params: { path: { name: detail.name } },
                body: { visibility: next },
              });
              reload();
            } catch (e) {
              setError(message(e, "바꾸지 못했습니다."));
            } finally {
              setBusy(false);
            }
          }}
        >
          <span aria-hidden className="h-4 w-4 rounded-full bg-white" />
        </button>
        <span className="text-14 text-ink">{isPublic ? "공개 · 누구나 탐색에서 찾아 볼 수 있습니다" : "비공개 · 나만 볼 수 있습니다"}</span>
      </div>
    </Section>
  );
}

function Delete({ detail }: { detail: Detail }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <section
      aria-label="모듈 삭제"
      className="rounded-r10 border border-sev-critical bg-surface p-4"
    >
      <h2 className="text-16 font-semibold text-sev-critical-fg">모듈 삭제</h2>
      <p className="mt-2 text-ink-2">
        모든 버전과 검사 결과, 별표가 함께 지워지며 되돌릴 수 없습니다. 다른
        사람이 가져간 사본은 그대로 남습니다.
      </p>
      <Dialog
        open={open}
        onOpenChange={(value) => {
          setOpen(value);
          setTyped("");
          setError("");
        }}
      >
        <DialogTrigger asChild>
          <Button type="button" variant="danger" className="mt-4">
            이 모듈 삭제
          </Button>
        </DialogTrigger>
        <DialogContent>
          <DialogTitle className="text-lg font-semibold">
            @{detail.owner}/{detail.name} 삭제
          </DialogTitle>
          <DialogDescription className="mt-1 text-ink-2">
            되돌릴 수 없습니다. 계속하려면 모듈 이름{" "}
            <strong className="break-all text-ink">{detail.name}</strong>을(를)
            그대로 입력하세요.
          </DialogDescription>
          <form
            className="mt-4 space-y-4"
            onSubmit={async (e) => {
              e.preventDefault();
              if (typed !== detail.name) return;
              setBusy(true);
              setError("");
              try {
                await api.DELETE("/api/repositories/{name}", {
                  params: {
                    path: { name: detail.name },
                    query: { confirm: typed },
                  },
                });
                router.push(`/@${detail.owner}`);
              } catch (e) {
                setError(message(e, "삭제하지 못했습니다."));
                setBusy(false);
              }
            }}
          >
            <div>
              <label className="label" htmlFor="delete-confirm">
                모듈 이름 확인
              </label>
              <input
                id="delete-confirm"
                className="input"
                autoComplete="off"
                spellCheck={false}
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
              />
            </div>
            {error && (
              <p role="alert" className="text-sev-critical-fg">
                {error}
              </p>
            )}
            <Button
              type="submit"
              variant="danger"
              disabled={busy || typed !== detail.name}
            >
              {busy ? "삭제 중…" : "영구 삭제"}
            </Button>
          </form>
        </DialogContent>
      </Dialog>
    </section>
  );
}

export function ModuleSettings({
  detail,
  reload,
}: {
  detail: Detail;
  reload: () => void;
}) {
  return (
    <div className="max-w-3xl space-y-5">
      <Basics
        key={`${detail.name}:${detail.description}`}
        detail={detail}
        reload={reload}
      />
      <VisibilitySetting detail={detail} reload={reload} />
      <Delete detail={detail} />
    </div>
  );
}
