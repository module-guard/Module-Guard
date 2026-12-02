// 화면에서 클라이언트가 직접 집계하는 값들. 화면 코드에서 떼어 내 단위 테스트한다.

/** 키별 개수를 많은 순으로. */
export function countBy<T>(items: T[], key: (t: T) => string): [string, number][] {
  const m = new Map<string, number>();
  for (const it of items) m.set(key(it), (m.get(key(it)) ?? 0) + 1);
  return [...m].sort((a, b) => b[1] - a[1]);
}

/** counts 키 `kind:change`(예: resource:added)를 종류별로 나눈다. 콜론이 없으면 "기타". */
export function parseKindCounts(counts: Record<string, number>): Map<string, Record<string, number>> {
  const rows = new Map<string, Record<string, number>>();
  for (const [k, v] of Object.entries(counts)) {
    const at = k.indexOf(":");
    const [kind, change] = at >= 0 ? [k.slice(0, at), k.slice(at + 1)] : ["기타", k];
    rows.set(kind, { ...(rows.get(kind) ?? {}), [change]: v });
  }
  return rows;
}

/** 같은 정책의 두 평가 사이에서 "확인됨" 지표 수의 차. 정책이 다르면 null (비교하지 않는다). */
export function confirmedDelta(
  a: { policy_version: string; metrics?: { status: string }[] | null },
  b?: { policy_version: string; metrics?: { status: string }[] | null },
): number | null {
  if (!b || a.policy_version !== b.policy_version) return null;
  const n = (x: typeof a) => (x.metrics ?? []).filter((m) => m.status === "confirmed").length;
  return n(a) - n(b);
}

/** 이름 접두어(첫 `_` 앞)를 min개 이상 공유하면 한 묶음, 나머지는 rest. */
export function groupByPrefix<T extends { name: string }>(items: T[], min = 3): { groups: [string, T[]][]; rest: T[] } {
  const prefix = (v: T) => v.name.split("_")[0];
  const count = new Map<string, number>();
  for (const v of items) count.set(prefix(v), (count.get(prefix(v)) ?? 0) + 1);
  const named = new Map<string, T[]>();
  const rest: T[] = [];
  for (const v of items) {
    if ((count.get(prefix(v)) ?? 0) >= min && v.name.includes("_")) named.set(`${prefix(v)}_*`, [...(named.get(`${prefix(v)}_*`) ?? []), v]);
    else rest.push(v);
  }
  return { groups: [...named], rest };
}
