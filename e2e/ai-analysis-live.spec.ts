import { test, expect } from "@playwright/test";
import { readFileSync, writeFileSync } from "node:fs";

test.skip(
  process.env.AI_BROWSER_OCI !== "1",
  "Explicit isolated OCI browser test only",
);

test("browser runs AI analysis through the real isolated OCI stack", async ({
  page,
  context,
}) => {
  test.setTimeout(150_000);
  const input = JSON.parse(
    readFileSync(process.env.AI_BROWSER_CONFIG!, "utf8"),
  );
  await context.addCookies([
    {
      name: "mg_session",
      value: input.cookie,
      url: "http://localhost:3198",
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  const posts: string[] = [];
  const gets: string[] = [];
  page.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (!path.includes("/ai-analyses")) return;
    if (req.method() === "POST") posts.push(req.headers()["idempotency-key"]);
    if (req.method() === "GET") gets.push(path);
  });
  const response = page.waitForResponse(
    (res) =>
      res.url().endsWith("/ai-analyses") && res.request().method() === "POST",
  );
  await page.goto(`/@alice/repo/scans/${input.scan}`);
  const panel = page.getByRole("region", { name: "AI 보안 분석" });
  await panel.getByRole("button", { name: "AI 분석 시작" }).click();
  const posted = await response;
  expect(posted.status()).toBe(202);
  const data = await posted.json();
  expect(data.id).toBeTruthy();
  expect(data.job_id).toBeTruthy();
  expect(data.id).not.toBe(data.job_id);
  expect(posts).toHaveLength(1);
  expect(posts[0]).toBeTruthy();
  writeFileSync(input.response, JSON.stringify(data));
  await expect(panel.getByRole("button", { name: "분석 중" })).toBeDisabled();
  await expect(panel.getByText("Fake HTTPS result")).toBeVisible({
    timeout: 120_000,
  });
  await expect(panel.getByText(/VERIFIED/)).toBeVisible();
  await panel.getByText(/Test risk/).click();
  await expect(panel.getByText(/코드:.*main.tf/)).toBeVisible();
  await expect(panel.getByText(/Checkov 탐지:/)).toBeVisible();
  expect(gets.some((path) => path.endsWith(data.id))).toBe(true);
  expect(gets.some((path) => path.endsWith(data.job_id))).toBe(false);
  expect(posts).toHaveLength(1);
  await page.getByRole("button", { name: "의존성", exact: true }).click();
  await page.getByRole("button", { name: /전체 그래프/ }).click();
  await expect(page.getByText(/AI 위험 경로에 포함된 노드/)).toBeVisible();
  await expect(
    page.locator('.react-flow__node [style*="outline: rgb(220, 38, 38)"]'),
  ).toBeVisible({ timeout: 30_000 });
  await expect(panel.getByRole("status")).toHaveText(/COMPLETED/, {
    timeout: 60_000,
  });
  await page.reload();
  await expect(panel.getByText("Fake HTTPS result")).toBeVisible({
    timeout: 20_000,
  });
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(panel.getByText("Fake HTTPS result")).toBeVisible();
  const bounds = await panel.boundingBox();
  expect(bounds).not.toBeNull();
  expect(bounds!.x).toBeGreaterThanOrEqual(0);
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(375);
  await page.screenshot({ path: test.info().outputPath("mobile.png") });
});
