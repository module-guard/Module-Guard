"use client";
import Link from "next/link";
import { useState } from "react";
import { FileDiff, ShieldCheck, UserRound } from "lucide-react";
import { api, unwrap } from "@/api/client";
import { useApi } from "@/api/hooks";
import type { components } from "@/api/generated/schema";
import { State, Time } from "./live-shared";
import { buttonVariants } from "./ui/button";
import { HashChip } from "./ui/hash-chip";
import { Notice } from "./scan-visuals";

type Node = components["schemas"]["LineageNode"];
export const relationWords: Record<string, string> = { ORIGINAL: "원본", VERSION: "새 버전", FORK: "복사·파생" };
export const comparisonWords: Record<string, string> = { IDENTICAL: "파일 동일", CHANGED: "파일 변경", NOT_COMPARABLE: "비교 불가" };
const changeWords: Record<string, string> = { ADDED: "추가됨", REMOVED: "삭제됨", MODIFIED: "수정됨" };
export const nodeHref = (n: Node) => `/@${n.ref.owner}/${n.ref.name}?version=${encodeURIComponent(n.ref.version ?? "")}&tab=versions&view=trust`;

/** 선택한 계보 노드의 상세. 선택 전에도 같은 크기의 자리를 차지해 레이아웃이 움직이지 않는다. */
export function LineageDetail({ node }: { node?: Node }) {
  return (
    <aside aria-label="계보 상세" className="min-h-[22rem] min-w-0 break-all rounded-r10 border border-line bg-surface p-4">
      {!node ? (
        <div className="flex h-full min-h-[18rem] flex-col items-center justify-center gap-2 text-center">
          <ShieldCheck size={24} aria-hidden className="text-ink-3" />
          <p className="text-14 font-semibold text-ink">노드를 선택하세요</p>
          <p className="text-13 text-ink-3">그래프의 노드나 아래 목록의 항목을 누르면 출처·게시자·파일 변경을 봅니다.</p>
        </div>
      ) : (
        <>
          <h3 className="text-16 font-semibold">@{node.ref.owner}/{node.ref.name} {node.ref.version}</h3>
          <p className="mt-1 text-13 text-ink-3">
            관계: {relationWords[node.relation] ?? node.relation} · {comparisonWords[node.comparison.status] ?? node.comparison.status}
          </p>
          <dl className="mt-4 space-y-3 text-13">
            <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-center gap-2">
              <dt className="text-ink-3">게시자</dt>
              <dd className="flex flex-wrap items-center gap-2">
                <span>{node.publisher.login ?? (node.publisher.system ? "시스템" : "기록 없음")}</span>
                {node.author_asserted && (
                  <span className="inline-flex h-6 items-center gap-1 rounded-full bg-canvas px-2 text-12 text-ink-2"><UserRound size={12} aria-hidden />작성자 주장</span>
                )}
              </dd>
            </div>
            <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-center gap-2">
              <dt className="text-ink-3">SHA-256</dt>
              <dd>{node.manifest_sha256 ? <HashChip value={node.manifest_sha256} head={8} tail={8} /> : "기록 없음"}</dd>
            </div>
            <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-center gap-2">
              <dt className="text-ink-3">원본 commit</dt>
              <dd>{node.source.commit_hash ? <HashChip value={node.source.commit_hash} head={8} tail={8} /> : "미확인"}</dd>
            </div>
            <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-2">
              <dt className="text-ink-3">게시</dt>
              <dd><Time value={node.published_at} />{node.file_count != null && ` · 파일 ${node.file_count}개`} · 경로 {node.source.module_path || "."}</dd>
            </div>
          </dl>
          <p className="mt-3 text-13">
            <span className="mr-2 inline-flex h-6 items-center gap-1 rounded-full bg-sev-medium-bg px-2 text-12 font-semibold text-sev-medium-fg"><FileDiff size={12} aria-hidden />{comparisonWords[node.comparison.status] ?? node.comparison.status}</span>
            추가 {node.comparison.added} · 삭제 {node.comparison.removed} · 수정 {node.comparison.modified} · 동일 {node.comparison.unchanged}
          </p>
          <div className="mt-3">
            <Notice title="게시자는 코드 작성자와 다를 수 있습니다">backfilled·author_asserted 표시는 기록 방식일 뿐 신뢰를 보증하지 않습니다.</Notice>
          </div>
          <Link href={nodeHref(node)} className={`${buttonVariants({ size: "sm" })} mt-3`}>이 버전의 검사·서명 근거 열기</Link>
        </>
      )}
    </aside>
  );
}

/** 선택한 노드와 부모 사이의 파일 변경. API가 주는 SHA-256·크기만 보여 주고, 내용 diff는 만들지 않는다. */
export function FileChanges({ node }: { node: Node }) {
  const [offset, setOffset] = useState(0);
  const [filter, setFilter] = useState("");
  const [q, setQ] = useState("");
  const r = useApi(
    (signal) =>
      unwrap(
        api.GET("/api/repositories/{owner}/{name}/lineage/diff", {
          params: { path: { owner: node.ref.owner, name: node.ref.name }, query: { version: node.ref.version ?? undefined, offset, limit: 50 } },
          signal,
        }),
      ),
    `lineage-diff:${node.ref.id}:${offset}`,
  );
  const files = (r.data?.files ?? []).filter((f) => (!filter || f.change === filter) && (!q || f.path.toLowerCase().includes(q.toLowerCase())));
  const field = "h-ctl-md rounded-r6 border border-line-strong bg-surface px-3 text-14";
  return (
    <section aria-label="파일 변경" className="rounded-r10 border border-line bg-surface">
      <div className="flex flex-wrap items-center gap-2 p-3">
        <input aria-label="파일 검색" placeholder="이 페이지에서 파일 경로 검색" className={`${field} min-w-0 flex-[1_1_12rem]`} value={q} onChange={(e) => setQ(e.target.value)} />
        <select aria-label="변경 종류" className={field} value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="">전체</option>
          {Object.entries(changeWords).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        {r.data && (
          <span className="ml-auto text-13 text-ink-3">
            선택 버전{r.data.parent ? `과 부모(${r.data.parent.version ?? "-"})` : ""}의 파일 변경 · 총 {r.data.total}개 중 {offset + 1}–{offset + (r.data.files ?? []).length}
          </span>
        )}
      </div>
      {!r.data ? (
        <div className="px-3 pb-3"><State {...r} /></div>
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-13">
              <thead><tr>{["이름", "타입", "설명"].map((h) => <th key={h} className="bg-canvas px-4 py-3 text-left font-semibold text-ink-3">{h}</th>)}</tr></thead>
              <tbody>
                {files.map((f) => (
                  <tr key={f.path} className="border-t border-line">
                    <td className="px-4 py-3 font-mono text-12">{f.path}</td>
                    <td className="px-4 py-3">{changeWords[f.change] ?? f.change}</td>
                    <td className="px-4 py-3 font-mono text-12 text-ink-2">
                      {f.before && <>이전 {f.before.sha256.slice(0, 8)}… · {f.before.size.toLocaleString()} B</>}
                      {f.before && f.after && " → "}
                      {f.after && <>이후 {f.after.sha256.slice(0, 8)}… · {f.after.size.toLocaleString()} B</>}
                    </td>
                  </tr>
                ))}
                {!files.length && <tr><td colSpan={3} className="px-4 py-6 text-center text-ink-3">{r.data.total ? "조건에 맞는 파일이 없습니다." : "부모 대비 변경된 파일이 없거나 비교할 부모가 없습니다."}</td></tr>}
              </tbody>
            </table>
          </div>
          {(offset > 0 || r.data.next_offset != null) && (
            <div className="flex items-center justify-center gap-3 p-3">
              <button type="button" className={buttonVariants({ variant: "secondary", size: "sm" })} disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>이전 파일</button>
              <button type="button" className={buttonVariants({ variant: "secondary", size: "sm" })} disabled={r.data.next_offset == null} onClick={() => setOffset(r.data!.next_offset!)}>다음 파일</button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
