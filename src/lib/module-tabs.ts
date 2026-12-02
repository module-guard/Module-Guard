// 모듈 페이지 탭: 5그룹(개요·사용하기·보안·버전·출처·설정) + 하위 보기 `view`.
// 예전 ?tab= 값(interface, trust, reputation, versions, overview, use, security, settings)은 모두 계속 동작한다.
export type Group = "overview" | "use" | "security" | "versions" | "settings";
export type View = "use" | "io" | "list" | "trust" | "reputation" | "";

const groups: Group[] = ["overview", "use", "security", "versions", "settings"];
const views: Record<Group, View[]> = {
  overview: [],
  use: ["use", "io"],
  security: [],
  versions: ["list", "trust", "reputation"],
  settings: [],
};
const legacy: Record<string, { group: Group; view: View }> = {
  interface: { group: "use", view: "io" },
  trust: { group: "versions", view: "trust" },
  reputation: { group: "versions", view: "reputation" },
};

export function resolveTab(tab?: string | null, view?: string | null): { group: Group; view: View } {
  const old = tab ? legacy[tab] : undefined;
  if (old) return old;
  const group = groups.find((g) => g === tab) ?? "overview";
  const first = views[group][0] ?? "";
  const chosen = views[group].find((x) => x === view) ?? first;
  return { group, view: chosen };
}

/** 새 형식 주소. 기본값(개요, 첫 보기)은 쿼리에서 뺀다. */
export function tabQuery(group: Group, view: View = "", version?: string | null) {
  const q = new URLSearchParams();
  if (version) q.set("version", version);
  if (group !== "overview") q.set("tab", group);
  if (view && view !== views[group][0]) q.set("view", view);
  return q.toString();
}
