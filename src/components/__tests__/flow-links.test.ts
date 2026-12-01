import { describe, expect, it } from "vitest";
import { flowLinks } from "../analysis-tabs";

const node = (address: string, extra: object = {}) => ({ id: address, address, entity_type: "RESOURCE", external: false, opaque: false, resolved: true, sensitive_input: false, metadata: {}, ...extra });
const edge = (id: string, source: string, target: string, metadata: object = {}) => ({ id, source, target, type: "FLOWS_TO", metadata });

describe("flowLinks", () => {
  it("groups addresses by prefix and sums edges", () => {
    const links = flowLinks({
      nodes: [node("var.a"), node("var.b"), node("aws_s3_bucket.x")],
      edges: [edge("1", "var.a", "aws_s3_bucket.x"), edge("2", "var.b", "aws_s3_bucket.x")],
    } as never);
    expect(links).toEqual([{ from: "var.*", to: "aws_s3_bucket.*", value: 2, kind: "normal" }]);
  });
  it("keeps opaque and unresolved flows as their own hatched group instead of dropping them", () => {
    const links = flowLinks({
      nodes: [node("var.a"), node("module.n.out", { opaque: true })],
      edges: [edge("1", "var.a", "module.n.out"), edge("2", "var.a", "x.y", { resolved: false })],
    } as never);
    expect(links.map((l) => l.to)).toEqual(["외부 불투명·해석 불가"]);
    expect(links[0].value).toBe(2);
    expect(links[0].kind).toBe("opaque");
  });
});
