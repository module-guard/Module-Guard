import { describe, expect, it } from "vitest";
import { confirmedDelta, countBy, groupByPrefix, parseKindCounts } from "../aggregate";

describe("aggregate helpers", () => {
  it("parseKindCounts keeps uncertain and the tail of keys with more than one colon", () => {
    const rows = parseKindCounts({ "finding:uncertain": 5, "finding:added": 1, "a:b:c": 2 });
    expect(rows.get("finding")).toEqual({ uncertain: 5, added: 1 });
    expect(rows.get("a")).toEqual({ "b:c": 2 });
  });
  it("countBy sorts by count and keeps ties stable", () => {
    expect(countBy(["a", "b", "a", "c", "a", "b"], (x) => x)).toEqual([["a", 3], ["b", 2], ["c", 1]]);
  });
  it("parseKindCounts splits kind:change and puts keys without a colon under 기타", () => {
    const rows = parseKindCounts({ "resource:added": 4, "resource:removed": 1, "edge:unchanged": 9, odd: 2 });
    expect(rows.get("resource")).toEqual({ added: 4, removed: 1 });
    expect(rows.get("edge")).toEqual({ unchanged: 9 });
    expect(rows.get("기타")).toEqual({ odd: 2 });
  });
  it("confirmedDelta compares only inside one policy version", () => {
    const e = (p: string, ...s: string[]) => ({ policy_version: p, metrics: s.map((status) => ({ status })) });
    expect(confirmedDelta(e("v1", "confirmed", "confirmed", "failed"), e("v1", "confirmed"))).toBe(1);
    expect(confirmedDelta(e("v2", "confirmed"), e("v1", "confirmed"))).toBeNull();
    expect(confirmedDelta(e("v1", "confirmed"), undefined)).toBeNull();
  });
  it("groupByPrefix needs 3 sharing a prefix and an underscore", () => {
    const v = (name: string) => ({ name });
    const { groups, rest } = groupByPrefix([v("vpc_a"), v("vpc_b"), v("vpc_c"), v("subnet_a"), v("subnet_b"), v("name"), v("tags")]);
    expect(groups.map(([k, items]) => [k, items.length])).toEqual([["vpc_*", 3]]);
    expect(rest.map((x) => x.name)).toEqual(["subnet_a", "subnet_b", "name", "tags"]);
  });
});
