import { describe, expect, it } from "vitest";
import { flowLinks } from "../analysis-tabs";

const node = (address: string, entity_address: string, extra: object = {}) => ({ id: address, address, entity_address, entity_type: "RESOURCE", external: false, opaque: false, resolved: true, sensitive_input: false, metadata: {}, source_category: null, sink_category: null, ...extra });
const edge = (id: string, source: string, target: string, metadata: object = {}) => ({ id, source, target, type: "FLOWS_TO", metadata });

describe("flowLinks (real 2-hop chains)", () => {
  it("joins edges on entity_address: var -> resource -> output", () => {
    const links = flowLinks({
      nodes: [node("var.name", "var.name"), node("aws_s3_bucket.logs.bucket", "aws_s3_bucket.logs"), node("aws_s3_bucket.logs.id", "aws_s3_bucket.logs"), node("output.bucket_id", "output.bucket_id")],
      edges: [edge("1", "var.name", "aws_s3_bucket.logs.bucket"), edge("2", "aws_s3_bucket.logs.id", "output.bucket_id")],
    } as never);
    expect(links).toContainEqual({ from: "var.*", to: "aws_s3_bucket.*", value: 1, kind: "normal", col: 0 });
    expect(links).toContainEqual({ from: "aws_s3_bucket.*", to: "output.*", value: 1, kind: "normal", col: 1 });
  });
  it("marks a flow with no continuation as ending there instead of inventing a sink", () => {
    const links = flowLinks({
      nodes: [node("var.a", "var.a"), node("aws_x.y.z", "aws_x.y")],
      edges: [edge("1", "var.a", "aws_x.y.z")],
    } as never);
    expect(links.filter((l) => l.col === 1).map((l) => l.to)).toEqual(["여기서 끝"]);
  });
  it("keeps opaque and unresolved flows in a hatched last column instead of dropping them", () => {
    const links = flowLinks({
      nodes: [node("var.a", "var.a"), node("module.n.out", "module.n", { opaque: true })],
      edges: [edge("1", "var.a", "module.n.out"), edge("2", "var.a", "x.y", { resolved: false })],
    } as never);
    const last = links.filter((l) => l.col === 1);
    expect(last.map((l) => l.to)).toEqual(["외부 불투명·해석 불가", "외부 불투명·해석 불가"]);
    expect(last.every((l) => l.kind === "opaque")).toBe(true);
  });
});
