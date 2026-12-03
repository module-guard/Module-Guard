import { test, expect } from "@playwright/test";
import { scanFixture } from "./fixtures/analysis-coverage";

const scan = "11111111-1111-4111-8111-111111111111";
const run = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const job = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";

test("AI request retries with one key and polls the run ID", async ({
  page,
}) => {
  const keys: string[] = [];
  const gets: string[] = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const headers = {
      "access-control-allow-origin":
        request.headers().origin ?? "http://localhost:3199",
      "access-control-allow-credentials": "true",
      "access-control-allow-headers": "idempotency-key,content-type",
      "access-control-allow-methods": "GET,POST,OPTIONS",
    };
    if (request.method() === "OPTIONS")
      return route.fulfill({ status: 204, headers });
    if (
      path === `/api/scans/${scan}/ai-analyses` &&
      request.method() === "POST"
    ) {
      keys.push(request.headers()["idempotency-key"]);
      if (keys.length === 1)
        return route.fulfill({ status: 503, json: {}, headers });
      return route.fulfill({
        status: 202,
        json: {
          id: run,
          job_id: job,
          status: "RUNNING",
          mode: "FAKE_HTTP_TEST_ONLY",
        },
        headers,
      });
    }
    if (path === `/api/scans/${scan}/ai-analyses`)
      return route.fulfill({ json: [], headers });
    if (path.startsWith(`/api/scans/${scan}/ai-analyses/`)) {
      gets.push(path);
      return route.fulfill({
        headers,
        json: {
          id: run,
          status: "COMPLETED",
          model: "fake",
          report: {
            summary: "테스트 보고서",
            events: [],
            tool_calls: [],
            limitations: [],
            risks: [
              {
                risk_id: "r",
                title: "위험",
                path: ["node-a"],
                source_file: "main.tf",
                line_start: 1,
                line_end: 2,
                finding_ids: ["f"],
                condition: "조건",
                reasoning: "추론",
                recommendation: "조치",
                evidence_status: "VERIFIED",
              },
            ],
          },
        },
      });
    }
    if (path === `/api/scans/${scan}`)
      return route.fulfill({
        json: scanFixture({ id: scan, status: "COMPLETED" }),
        headers,
      });
    if (path === "/api/me")
      return route.fulfill({
        json: { user: null, login_available: true },
        headers,
      });
    return route.fulfill({ status: 404, json: {}, headers });
  });
  await page.goto(`/@dev-user/net/scans/${scan}`);
  const panel = page.getByRole("region", { name: "AI 보안 분석" });
  await panel.getByRole("button", { name: "AI 분석 시작" }).click();
  await expect(panel.getByRole("alert")).toContainText(
    "현재 AI 분석을 실행할 수 없습니다",
  );
  await panel.getByRole("button", { name: "AI 분석 시작" }).click();
  await expect(panel.getByText("테스트 보고서")).toBeVisible();
  await expect(panel.getByText(/VERIFIED/)).toBeVisible();
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  expect(gets).toContain(`/api/scans/${scan}/ai-analyses/${run}`);
  expect(gets.some((path) => path.endsWith(job))).toBe(false);
});

for (const [status, message] of [
  [409, "요청이 충돌"],
  [429, "사용 한도"],
  [503, "현재 AI 분석을 실행할 수 없습니다"],
] as const) {
  test(`shows ${status} without retrying automatically`, async ({ page }) => {
    let posts = 0;
    await page.route("**/api/**", async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      const headers = {
        "access-control-allow-origin":
          req.headers().origin ?? "http://localhost:3198",
        "access-control-allow-credentials": "true",
        "access-control-allow-headers": "idempotency-key,content-type",
        "access-control-allow-methods": "GET,POST,OPTIONS",
      };
      if (req.method() === "OPTIONS")
        return route.fulfill({ status: 204, headers });
      if (
        path === `/api/scans/${scan}/ai-analyses` &&
        req.method() === "POST"
      ) {
        posts++;
        return route.fulfill({ status, json: {}, headers });
      }
      if (path === `/api/scans/${scan}/ai-analyses`)
        return route.fulfill({ json: [], headers });
      if (path === `/api/scans/${scan}`)
        return route.fulfill({
          json: scanFixture({ id: scan, status: "COMPLETED" }),
          headers,
        });
      if (path === "/api/me")
        return route.fulfill({
          json: { user: null, login_available: true },
          headers,
        });
      return route.fulfill({ status: 404, json: {}, headers });
    });
    await page.goto(`/@dev-user/net/scans/${scan}`);
    const panel = page.getByRole("region", { name: "AI 보안 분석" });
    await panel.getByRole("button", { name: "AI 분석 시작" }).click();
    await expect(panel.getByRole("alert")).toContainText(message);
    await page.waitForTimeout(3500);
    expect(posts).toBe(1);
  });
}
