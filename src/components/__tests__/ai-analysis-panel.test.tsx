import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { AiAnalysisPanel } from "../ai-analysis-panel";

describe("AI analysis panel", () => {
  it("shows the disabled state and empty history", () => {
    const html = renderToStaticMarkup(<AiAnalysisPanel runs={[]} />);
    expect(html).toContain("분석 이력이 없습니다");
    expect(html).toContain("disabled");
  });
  it.each([
    ["FAILED", "분석에 실패했습니다"],
    ["CANCELLED", "분석이 취소되었습니다"],
    ["TIMED_OUT", "분석 시간이 초과되었습니다"],
  ])("explains terminal status %s", (status, text) => {
    const html = renderToStaticMarkup(
      <AiAnalysisPanel
        runs={[{ id: "run", status, model: "fake", report: null }]}
      />,
    );
    expect(html).toContain(text);
  });
  it("shows evidence separately from inference", () => {
    const html = renderToStaticMarkup(
      <AiAnalysisPanel
        runs={[
          {
            id: "run",
            model: "model",
            status: "COMPLETED",
            report: {
              summary: "요약",
              analysis_mode: "MOCK",
              rejected_count: 2,
              rejected_reasons: { unknown_node: 2 },
              events: ["PREPARING", "COMPLETED"],
              tool_calls: ["get_resource"],
              limitations: [],
              risks: [
                {
                  risk_id: "r",
                  title: "위험 후보",
                  path: ["a", "b"],
                  source_file: "main.tf",
                  line_start: 1,
                  line_end: 2,
                  finding_ids: ["finding"],
                  condition: "조건",
                  reasoning: "추론",
                  recommendation: "조치",
                  evidence_status: "VERIFIED",
                },
              ],
            },
          },
        ]}
      />,
    );
    expect(html).toContain("MOCK");
    expect(html).toContain("근거 검증에서 제외된 위험: 2건");
    expect(html).toContain("unknown_node");
    expect(html).toContain("VERIFIED");
    expect(html).toContain("AI 추론");
    expect(html).toContain("취약점의 존재를 확정하지 않습니다");
  });
});
