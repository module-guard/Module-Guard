"use client";
import { useEffect, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ChevronDown, ChevronLeft, ChevronRight, Search, X } from "lucide-react";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import { State } from "./live-shared";
import { Button } from "./ui/button";
import { EmptyState } from "./ui/states";
import { RepositoryCard } from "./repository-card";
const sorts = [
  ["popular", "인기순"],
  ["recent", "최신순"],
  ["name", "이름순"],
] as const;
type Sort = (typeof sorts)[number][0];

export function Explore() {
  const router = useRouter();
  const pathname = usePathname();
  const query = useSearchParams();
  // 검색어·필터·정렬은 주소에 둔다(공유하고 뒤로 갈 수 있게).
  const search = query.get("q") || "";
  const provider = query.get("provider") || "";
  const sort = (sorts.find(([key]) => key === query.get("sort"))?.[0] ||
    "popular") as Sort;
  const offset = Math.max(0, Number(query.get("offset")) || 0);
  const [text, setText] = useState(search);
  useEffect(() => setText(search), [search]);
  function update(changes: Record<string, string>) {
    const next = new URLSearchParams(query);
    next.delete("offset");
    for (const [key, value] of Object.entries(changes))
      if (value) next.set(key, value);
      else next.delete(key);
    router.replace(next.size ? `${pathname}?${next}` : pathname, {
      scroll: false,
    });
  }
  const providers = useApi(
    (s) => unwrap(api.GET("/api/repository-providers", { signal: s })),
    "providers",
  );
  const r = useApi(
    (s) =>
      unwrap(
        api.GET("/api/repositories", {
          signal: s,
          params: {
            query: {
              limit: 20,
              offset,
              search: search || undefined,
              provider: provider || undefined,
              sort,
            },
          },
        }),
      ),
    `explore:${search}:${provider}:${sort}:${offset}`,
  );
  const setOffset = (value: number) => {
    const next = new URLSearchParams(query);
    if (value) next.set("offset", String(value));
    else next.delete("offset");
    router.replace(next.size ? `${pathname}?${next}` : pathname);
  };
  const selectClass =
    "h-ctl-md w-full appearance-none sm:w-auto rounded-r6 border border-line-strong bg-surface pl-3 pr-9 text-14 text-ink focus-visible:border-brand focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/30";
  return (
    <div className="page-enter">
      <h1 className="text-32 font-bold">탐색</h1>
      <p className="mt-2 text-14 text-ink-2">
        Terraform 모듈을 찾고, 보안·분석 상태를 비교해 보세요.
      </p>
      <form
        className="mt-6 grid grid-cols-2 gap-2 sm:flex sm:flex-wrap"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          update({ q: text.trim() });
        }}
      >
        <label className="relative col-span-2 min-w-0 sm:flex-[1_1_16rem]">
          <Search size={16} aria-hidden className="pointer-events-none absolute left-3 top-3 text-ink-3" />
          <input
            aria-label="모듈 검색"
            className="h-ctl-md w-full rounded-r6 border border-line-strong bg-surface pl-9 pr-3 text-14 placeholder:text-ink-3 focus-visible:border-brand focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/30"
            placeholder="모듈 이름 또는 설명 검색"
            maxLength={256}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        <span className="relative block">
          <select
            aria-label="Provider"
            className={selectClass}
            value={provider}
            onChange={(e) => update({ provider: e.target.value })}
          >
            <option value="">모든 provider</option>
            {(providers.data || []).map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
          <ChevronDown size={16} aria-hidden className="pointer-events-none absolute right-3 top-3 text-ink-3" />
        </span>
        <span className="relative block">
          <select
            aria-label="정렬"
            className={selectClass}
            value={sort}
            onChange={(e) =>
              update({ sort: e.target.value === "popular" ? "" : e.target.value })
            }
          >
            {sorts.map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
          <ChevronDown size={16} aria-hidden className="pointer-events-none absolute right-3 top-3 text-ink-3" />
        </span>
        <Button type="submit" className="max-sm:hidden">
          <Search /> 검색
        </Button>
      </form>
      {!r.data ? (
        <State {...r} />
      ) : (
        <>
          <div className="mt-6 flex flex-wrap items-center gap-2 text-13 text-ink-3">
            <span>
              표시 중 {r.data.length}개{r.data.length >= 20 ? " · 다음 페이지 있음" : ""}
            </span>
            {search && (
              <Chip label={`검색: ${search}`} onClear={() => update({ q: "" })} />
            )}
            {provider && (
              <Chip label={provider} onClear={() => update({ provider: "" })} />
            )}
          </div>
          <div className="mt-3 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {r.data.map((card) => (
              <RepositoryCard key={`${card.owner}/${card.name}`} card={card} />
            ))}
          </div>
          {!r.data.length && (
            <EmptyState
              title={search || provider ? "조건에 맞는 모듈이 없습니다." : "아직 공개된 모듈이 없습니다."}
              desc={search || provider ? "검색어나 provider 필터를 바꿔 보세요." : undefined}
            />
          )}
          {(offset > 0 || r.data.length >= 20) && (
            <nav className="my-6 flex items-center justify-center gap-3" aria-label="페이지">
              <Button variant="secondary" size="sm" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 20))}>
                <ChevronLeft /> 이전
              </Button>
              <span className="text-13 text-ink-3 tabular-nums">
                {r.data.length ? offset + 1 : 0}–{offset + r.data.length}
              </span>
              <Button variant="secondary" size="sm" disabled={r.data.length < 20} onClick={() => setOffset(offset + 20)}>
                다음 <ChevronRight />
              </Button>
            </nav>
          )}
        </>
      )}
    </div>
  );
}

function Chip({ label, onClear }: { label: string; onClear: () => void }) {
  return (
    <button
      type="button"
      onClick={onClear}
      aria-label={`${label} 필터 지우기`}
      className="inline-flex h-ctl-sm items-center gap-1 rounded-full border border-brand bg-brand-soft px-3 text-13 font-semibold text-brand-text"
    >
      {label}
      <X size={14} aria-hidden />
    </button>
  );
}
