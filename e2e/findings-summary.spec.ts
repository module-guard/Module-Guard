import { test, expect, type Page } from "@playwright/test";
import { makeZip } from "./zip";

// #67 item 4 against the real isolated API: the heatmap and totals cover EVERY finding (the old client stopped at 500).
const STAMP = Date.now().toString(36);
const NAME = `fs-${STAMP}`;
const LOGIN = `fs-user-${STAMP}`;
// A fresh account per run: uploads are limited per user per hour (upload_preflights_per_hour), and
// dev-user already carries the rest of the suite.
const api = process.env.PLAYWRIGHT_API_URL || "http://localhost:8000";

const BUCKETS = 72; // 8 findings per public bucket in the isolated stack: 576 > the old 500-row client cap
const MAIN =
  Array.from({ length: BUCKETS }, (_, i) =>
    [`resource "aws_s3_bucket" "b${i}" {`, `  bucket = "${NAME}-${i}"`, '  acl    = "public-read"', "}"].join("\n"),
  ).join("\n\n") + "\n";

async function publish(page: Page) {
  await page.context().addCookies([{ name: "mg_dev_login", value: LOGIN, url: api }]);
  await page.goto("/new");
  await page.getByRole("link", { name: "GitHub로 로그인" }).first().click();
  await expect(page.getByRole("button", { name: `계정 메뉴: ${LOGIN}` })).toBeVisible();
  await page.getByRole("tab", { name: "zip 파일" }).click();
  await page.locator("#source-zip").setInputFiles({
    name: `${NAME}.zip`,
    mimeType: "application/zip",
    buffer: makeZip({ "main.tf": MAIN, "README.md": "# many findings\n" }),
  });
  await page.getByRole("button", { name: "확인", exact: true }).click();
  await expect(page.getByRole("region", { name: "확인 결과" })).toBeVisible({ timeout: 120000 });
  await page.getByLabel("이름", { exact: true }).fill(NAME);
  const ack = page.getByLabel("비밀값이 아님을 확인했습니다");
  if (await ack.isVisible()) await ack.check();
  await page.getByRole("button", { name: "올리기", exact: true }).click();
  await expect(page.getByText("공개로 등록됨")).toBeVisible({ timeout: 360000 });
}

test("security tab: totals and heatmap come from the server and cover more than 500 findings", async ({ page }) => {
  test.setTimeout(600000);
  await publish(page);
  const summary = page.waitForResponse((r) => r.url().includes("/findings/summary") && r.status() === 200);
  await page.getByRole("button", { name: /^보안 설정/ }).click();
  const body = await (await summary).json();
  // More findings than the old 500-row client cap could ever count.
  expect(body.total).toBeGreaterThan(500);
  expect(body.rule_count).toBeGreaterThan(1);
  expect(body.rules[0].count).toBeGreaterThanOrEqual(BUCKETS);
  expect(body.cells.reduce((n: number, c: { count: number }) => n + c.count, 0)).toBeLessThanOrEqual(body.total);

  const heat = page.getByRole("region", { name: "규칙 × 파일 히트맵" });
  await expect(heat).toBeVisible();
  await expect(heat).toContainText(`집계 범위: 탐지 ${body.total.toLocaleString("ko-KR")}건 전체`);
  await expect(heat).not.toContainText("처음 500건만");
  await expect(heat.getByRole("heading")).toContainText(`${body.rules[0].rule_id}가 파일 ${body.rules[0].file_count}곳에 ${body.rules[0].count}건`);
  // The pager knows the real total, and the first rule group shows the full count of its rule.
  await expect(page.getByText(`/ 전체 ${body.total.toLocaleString("ko-KR")}건`)).toBeVisible();
  await expect(page.getByText(new RegExp(`리소스 ${body.rules[0].resource_count}개 · 탐지 ${body.rules[0].count}건`)).first()).toBeVisible();
  // The last page is the real last page.
  const last = Math.floor((body.total - 1) / 20) * 20;
  for (let offset = 20; offset <= last; offset += 20) await page.getByRole("button", { name: "다음" }).click();
  await expect(page.getByRole("button", { name: "다음" })).toBeDisabled();
});
