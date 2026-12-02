import { test, expect, type Page } from "@playwright/test";
import { makeZip } from "./zip";

// #67 items 6 and 9 against the real isolated API: graph group counts and the stored-source excerpt.
const STAMP = Date.now().toString(36);
const NAME = `ge-${STAMP}`;
const LOGIN = `ge-user-${STAMP}`;
// A fresh account per run: uploads are limited per user per hour (upload_preflights_per_hour), and
// dev-user already carries the rest of the suite.
const api = process.env.PLAYWRIGHT_API_URL || "http://localhost:8000";

const MAIN = [
  'resource "aws_s3_bucket" "logs" {',
  "  bucket = var.name",
  '  acl    = "public-read"',
  '  tags   = { db_password = "example-db-password" }',
  "}",
  'output "bucket_id" {',
  "  value = aws_s3_bucket.logs.id",
  "}",
].join("\n") + "\n";
const VARIABLES = 'variable "name" {\n  type        = string\n  description = "Bucket name"\n}\n';

async function publish(page: Page) {
  await page.context().addCookies([{ name: "mg_dev_login", value: LOGIN, url: api }]);
  await page.goto("/new");
  await page.getByRole("link", { name: "GitHub로 로그인" }).first().click();
  await expect(page.getByRole("button", { name: `계정 메뉴: ${LOGIN}` })).toBeVisible();
  await page.getByRole("tab", { name: "zip 파일" }).click();
  await page.locator("#source-zip").setInputFiles({
    name: `${NAME}.zip`,
    mimeType: "application/zip",
    buffer: makeZip({ "main.tf": MAIN, "variables.tf": VARIABLES, "README.md": "# x\n" }),
  });
  await page.getByRole("button", { name: "확인", exact: true }).click();
  await expect(page.getByRole("region", { name: "확인 결과" })).toBeVisible({ timeout: 120000 });
  await page.getByLabel("이름", { exact: true }).fill(NAME);
  const ack = page.getByLabel("비밀값이 아님을 확인했습니다");
  if (await ack.isVisible()) await ack.check();
  await page.getByRole("button", { name: "올리기", exact: true }).click();
  await expect(page.getByText("공개로 등록됨")).toBeVisible({ timeout: 240000 });
}

test("scan detail: group summary of the dependency graph and real code evidence", async ({ page }) => {
  test.setTimeout(420000);
  await publish(page);

  // --- item 6: the dependency tab groups the graph by kind, counted by the server.
  await page.getByRole("button", { name: /^의존성/ }).click();
  const groups = page.getByRole("region", { name: "그래프 묶음 요약" });
  await expect(groups).toContainText(/노드 \d+개 · 연결 \d+개를 종류별로 묶어 보여 줍니다/);
  await expect(groups.getByRole("button", { name: /^var\.\* \(1\)$/ })).toBeVisible();
  await expect(groups.getByRole("button", { name: /^output\.\* \(1\)$/ })).toBeVisible();
  const bucket = groups.getByRole("button", { name: /^aws_s3_bucket\.\* \(1\)$/ });
  await bucket.click();
  await expect(bucket).toHaveAttribute("aria-expanded", "true");
  const members = groups.getByRole("group", { name: "aws_s3_bucket.* 선언 목록" });
  await expect(members).toContainText("aws_s3_bucket.logs");
  await members.getByRole("button", { name: "이 노드 중심으로 보기" }).click();
  await expect(page.getByLabel("중심 주소", { exact: true })).toHaveValue("aws_s3_bucket.logs");
  await bucket.click();
  await expect(groups.getByRole("group", { name: /선언 목록/ })).toHaveCount(0);

  // --- item 9: a finding's real lines from the stored snapshot, secrets masked.
  await page.getByRole("button", { name: /^요약/ }).click();
  // The first risk path is selected as soon as the list loads, which already asks for its excerpt:
  // listen before opening the accordion so the response cannot be missed.
  const excerptResponse = page.waitForResponse((r) => r.url().includes("/source-excerpt") && r.status() === 200, { timeout: 90000 });
  await page.locator("summary").filter({ hasText: "위험 경로·코드 근거" }).click();
  const paths = page.getByRole("region", { name: "정적 위험 경로" });
  await expect(paths.getByRole("list", { name: "위험 경로 목록" })).toBeVisible({ timeout: 60000 });
  const body = await (await excerptResponse).text();
  // The raw response never carries the secret-looking value, only the mask.
  expect(body).not.toContain("example-db-password");
  const code = paths.getByRole("region", { name: "소스 코드 근거" });
  await expect(code).toContainText("main.tf");
  await expect(code).toContainText('resource "aws_s3_bucket" "logs" {');
  await expect(code.locator('[data-highlighted="true"]').first()).toBeVisible();
  await expect(code).toContainText("저장된 소스 스냅샷의 실제 줄입니다");
  await expect(code).not.toContainText("example-db-password");
  await expect(code).toContainText("••••");
});
