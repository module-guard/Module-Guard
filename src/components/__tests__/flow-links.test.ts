import { describe, expect, it } from "vitest";
import { flowLinks } from "../analysis-tabs";

const node = (address: string, extra: object = {}) => ({ id: address, address, entity_type: "RESOURCE", external: false, opaque: false, resolved: true, sensitive_input: false, metadata: {}, source_category: null, sink_category: null, ...extra });
const edge = (id: string, source: string, target: string, metadata: object = {}) => ({ id, source, target, type: "FLOWS_TO", metadata });

describe("flowLinks (3 columns)", () => {
  it("builds source group -> via entity -> sink category from real node fields", () => {
    const links = flowLinks({
      nodes: [node("var.a"), node("var.b"), node("aws_s3_bucket.x", { sink_category: "UNKNOWN" })],
      edges: [edge("1", "var.a", "aws_s3_bucket.x"), edge("2", "var.b", "aws_s3_bucket.x")],
    } as never);
    expect(links).toEqual([
      { from: "var.*", to: "aws_s3_bucket.*", value: 2, kind: "normal", col: 0 },
      { from: "aws_s3_bucket.*", to: "분류 없음", value: 2, kind: "normal", col: 1 },
    ]);
  });
  it("keeps opaque and unresolved flows in a hatched last column instead of dropping them", () => {
    const links = flowLinks({
      nodes: [node("var.a"), node("module.n.out", { opaque: true })],
      edges: [edge("1", "var.a", "module.n.out"), edge("2", "var.a", "x.y", { resolved: false })],
    } as never);
    const last = links.filter((l) => l.col === 1);
    expect(last.map((l) => l.to)).toEqual(["외부 불투명·해석 불가", "외부 불투명·해석 불가"]);
    expect(last.every((l) => l.kind === "opaque")).toBe(true);
  });
});
