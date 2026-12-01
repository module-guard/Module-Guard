import { describe, expect, it } from "vitest";
import { resolveTab, tabQuery } from "../module-tabs";

describe("module tabs", () => {
  it.each([
    [null, null, "overview", ""],
    ["overview", null, "overview", ""],
    ["use", null, "use", "use"],
    ["interface", null, "use", "io"],
    ["use", "io", "use", "io"],
    ["security", null, "security", ""],
    ["versions", null, "versions", "list"],
    ["trust", null, "versions", "trust"],
    ["reputation", null, "versions", "reputation"],
    ["versions", "trust", "versions", "trust"],
    ["settings", null, "settings", ""],
    ["nonsense", "x", "overview", ""],
    ["use", "bogus", "use", "use"],
  ])("tab=%s view=%s -> %s/%s", (tab, view, group, v) => {
    expect(resolveTab(tab, view)).toEqual({ group, view: v });
  });
  it("omits defaults and keeps the version", () => {
    expect(tabQuery("overview")).toBe("");
    expect(tabQuery("use", "use", "v1.0.0")).toBe("version=v1.0.0&tab=use");
    expect(tabQuery("versions", "trust")).toBe("tab=versions&view=trust");
  });
});
