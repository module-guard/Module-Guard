"use client";
import Image from "next/image";
import Link from "next/link";
import { useState } from "react";
import { useSearchParams } from "next/navigation";
import { api, unwrap } from "@/api/client";
import { explainScanError } from "@/api/errors";
import { useApi } from "@/api/hooks";
import { GitFork, Package, RefreshCw, Star, Trash2 } from "lucide-react";
import { Pager, State } from "./live-shared";
import { Alert } from "./ui/alert";
import { buttonVariants } from "./ui/button";
import { StatTile } from "./ui/card";
import { EmptyState } from "./ui/states";
import {
  RepositoryCard,
  RepositorySecurityBadge,
  type Card,
} from "./repository-card";
const tabs = [
  ["owned", "모듈", "repository_count"],
  ["forked", "가져온 모듈", "fork_count"],
  ["starred", "별표", "star_count"],
] as const;
type Kind = (typeof tabs)[number][0];

/** 실패한 올리기는 주인에게만 보인다: 다시 올리거나 지울 수 있다. */
export function FailedCard({
  card,
  onChange,
}: {
  card: Card;
  onChange: () => void;
}) {
  const [error, setError] = useState("");
  return (
    <div className="flex flex-col gap-2 rounded-r10 border border-sev-critical bg-sev-critical-bg p-4">
      <h2 className="truncate text-16 font-semibold text-ink">{card.name}</h2>
      <RepositorySecurityBadge card={card} />
      <p className="text-13 text-sev-critical-fg">
        {card.failure
          ? explainScanError(card.failure)
          : "검사에 실패해 등록되지 않았습니다."}{" "}
        소유자에게만 보입니다.
      </p>
      {error && (
        <p role="alert" className="text-13 text-sev-critical-fg">
          {error}
        </p>
      )}
      <p className="mt-auto flex gap-2">
        <Link
          className={buttonVariants({ variant: "secondary", size: "sm" })}
          href={`/new?name=${encodeURIComponent(card.name)}`}
        >
          <RefreshCw aria-hidden /> 다시 시도
        </Link>
        <button
          type="button"
          className={buttonVariants({ variant: "danger", size: "sm" })}
          onClick={async () => {
            try {
              await api.DELETE("/api/repositories/{name}", {
                params: { path: { name: card.name } },
              });
              onChange();
            } catch (e) {
              setError((e as Error).message);
            }
          }}
        >
          <Trash2 aria-hidden /> 삭제
        </button>
      </p>
    </div>
  );
}

export function Profile({ login }: { login: string }) {
  const query = useSearchParams();
  const kind = (tabs.find(([key]) => key === query.get("tab"))?.[0] ||
    "owned") as Kind;
  const [offset, setOffset] = useState(0);
  const profile = useApi(
    (s) =>
      unwrap(
        api.GET("/api/users/{login}", {
          signal: s,
          params: { path: { login } },
        }),
      ),
    `user:${login}`,
  );
  const list = useApi(
    (s) =>
      unwrap(
        api.GET("/api/users/{login}/repositories", {
          signal: s,
          params: { path: { login }, query: { kind, limit: 20, offset } },
        }),
      ),
    `user:${login}:${kind}:${offset}`,
  );
  if (!profile.data)
    return (
      <State
        error={
          profile.error && /not found/i.test(profile.error)
            ? "사용자를 찾을 수 없습니다."
            : profile.error
        }
        retry={profile.retry}
      />
    );
  const user = profile.data;
  return (
    <div className="page-enter">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-center gap-4">
          {user.avatar_url ? (
            <Image
              src={user.avatar_url}
              alt=""
              width={64}
              height={64}
              className="h-16 w-16 rounded-full"
            />
          ) : (
            <span className="flex h-16 w-16 items-center justify-center rounded-full bg-brand-soft text-20 font-bold uppercase text-brand-text">
              {user.login.slice(0, 2)}
            </span>
          )}
          <div className="min-w-0">
            <h1 className="truncate text-32 font-bold">{user.name || user.login}</h1>
            <p className="text-14 text-ink-3">@{user.login}</p>
          </div>
        </div>
        <div className="grid w-full grid-cols-3 gap-3 sm:w-auto">
          <StatTile className="sm:w-36" icon={<Package size={16} aria-hidden />} label="모듈" value={user.repository_count} />
          <StatTile className="sm:w-36" icon={<GitFork size={16} aria-hidden />} label="가져온 모듈" value={user.fork_count} />
          <StatTile className="sm:w-36" icon={<Star size={16} aria-hidden />} label="별표" value={user.star_count} />
        </div>
      </div>
      {user.mirror && (
        <Alert className="mt-5" tone="info" title="미러 계정입니다">
          공개 원본 저장소의 특정 릴리스를 그대로 옮겨 검사해 둔 것으로, ModuleGuard가
          운영하며 원 저작자와는 무관합니다. 각 모듈 페이지에 원본 주소와
          라이선스가 있습니다.
        </Alert>
      )}
      <nav
        className="mb-6 mt-6 flex gap-1 overflow-x-auto border-b border-line"
        aria-label="프로필 탭"
      >
        {tabs.map(([key, label, count]) => (
          <Link
            key={key}
            href={`/@${user.login}${key === "owned" ? "" : `?tab=${key}`}`}
            scroll={false}
            onClick={() => setOffset(0)}
            aria-current={kind === key ? "page" : undefined}
            className={`whitespace-nowrap border-b-2 px-3 py-3 text-14 ${kind === key ? "border-brand font-semibold text-brand-text" : "border-transparent text-ink-3 hover:text-navy"}`}
          >
            {label}
            <span className="ml-1.5 text-13 font-normal tabular-nums text-ink-3">
              {user[count]}
            </span>
          </Link>
        ))}
      </nav>
      {!list.data ? (
        <State {...list} />
      ) : (
        <>
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {list.data.map((card) =>
              card.state === "FAILED" && user.is_self ? (
                <FailedCard
                  key={card.name}
                  card={card}
                  onChange={() => {
                    list.retry();
                    profile.retry();
                  }}
                />
              ) : (
                <RepositoryCard
                  key={`${card.owner}/${card.name}`}
                  card={card}
                />
              ),
            )}
          </div>
          {!list.data.length && (
            <EmptyState
              title={kind === "owned" ? "아직 올린 모듈이 없습니다." : kind === "forked" ? "가져온 모듈이 없습니다." : "별표한 모듈이 없습니다."}
              desc={kind === "starred" ? "탐색에서 마음에 드는 모듈에 별표를 눌러 보세요." : undefined}
            />
          )}
          <Pager
            offset={offset}
            count={list.data.length}
            setOffset={setOffset}
          />
        </>
      )}
    </div>
  );
}
