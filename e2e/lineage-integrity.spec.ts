import { test, expect, type Page } from "@playwright/test";
import { makeZip } from "./zip";

// #67 items 7, 8 and 10 against the real isolated API: integrity chain from the detail response,
// comparison counts with kind/change split by the server, and a real content diff between versions.
const STAMP = Date.now().toString(36);
const NAME = `li-${STAMP}`;
const LOGIN = `li-user-${STAMP}`;
// A fresh account per run: uploads are limited per user per hour (upload_preflights_per_hour), and
// dev-user already carries the rest of the suite.
const api = process.env.PLAYWRIGHT_API_URL || "http://localhost:8000";

const V1 = {
  "main.tf": ['resource "aws_vpc" "main" {', '  cidr_block = "10.0.0.0/16"', "}"].join("\n") + "\n",
  "variables.tf": 'variable "name" {\n  type = string\n  default = "x"\n}\n',
  "README.md": "# first\nold readme\n",
};
const V2 = {
  "main.tf": ['resource "aws_vpc" "main" {', '  cidr_block = "10.1.0.0/16"', '  tags = { db_password = "example-db-password" }', "}"].join("\n") + "\n",
  "variables.tf": V1["variables.tf"],
  "extra.tf": 'output "id" {\n  value = aws_vpc.main.id\n}\n',
};

async function upload(page: Page, files: Record<string, string>) {
  await page.getByRole("tab", { name: "zip 파일" }).click();
  await page.locator("#source-zip").setInputFiles({ name: `${NAME}.zip`, mimeType: "application/zip", buffer: makeZip(files) });
  await page.getByRole("button", { name: "확인", exact: true }).click();
  await expect(page.getByRole("region", { name: "확인 결과" })).toBeVisible({ timeout: 120000 });
}

test("overview integrity chain, comparison counts and a real content diff between two versions", async ({ page }) => {
  test.setTimeout(600000);
  await page.context().addCookies([{ name: "mg_dev_login", value: LOGIN, url: api }]);
  await page.goto("/new");
  await page.getByRole("link", { name: "GitHub로 로그인" }).first().click();
  await expect(page.getByRole("button", { name: `계정 메뉴: ${LOGIN}` })).toBeVisible();
  await upload(page, V1);
  await page.getByLabel("이름", { exact: true }).fill(NAME);
  const ack = page.getByLabel("비밀값이 아님을 확인했습니다");
  if (await ack.isVisible()) await ack.check();
  await page.getByRole("button", { name: "올리기", exact: true }).click();
  await expect(page.getByText("공개로 등록됨")).toBeVisible({ timeout: 240000 });

  await page.goto(`/new?repository=${NAME}`);
  await upload(page, V2);
  const acknowledge = page.getByLabel("비밀값이 아님을 확인했습니다");
  if (await acknowledge.isVisible()) await acknowledge.check();
  await page.getByRole("button", { name: "새 버전으로 올리기" }).click();
  await expect(page.getByText("v2 · 공개로 등록됨")).toBeVisible({ timeout: 240000 });

  // --- item 7: the overview gets its integrity chain from the detail response, with no extra /integrity call.
  const integrityCalls: string[] = [];
  page.on("request", (r) => {
    if (/\/api\/repositories\/[^/]+\/[^/]+\/integrity(\?|$)/.test(r.url())) integrityCalls.push(r.url());
  });
  await page.goto(`/@${LOGIN}/${NAME}`);
  await expect(page.getByText("업로드는 commit이 없습니다").first()).toBeVisible();
  await expect(page.getByText("기본 ZIP").first()).toBeVisible();
  await expect(page.locator("main")).not.toContainText("아직 없음");
  await page.waitForTimeout(1000);
  expect(integrityCalls).toEqual([]);

  // --- items 8 and 10: trust tab with two real versions.
  const compare = page.waitForResponse((r) => r.url().includes("/trust/compare") && r.status() === 200);
  await page.goto(`/@${LOGIN}/${NAME}?tab=versions&view=trust`);
  const body = await (await compare).json();
  // Every key is exactly kind:change and the structured items are the same numbers.
  for (const key of Object.keys(body.counts)) expect(key).toMatch(/^(resource|edge|finding):(added|removed|modified|unchanged|uncertain)$/);
  expect(Object.fromEntries(body.count_items.map((i: { kind: string; change: string; count: number }) => [`${i.kind}:${i.change}`, i.count]))).toEqual(body.counts);
  await expect(page.getByRole("group", { name: "변경 요약", exact: true })).toBeVisible();

  const files = page.getByRole("region", { name: "파일 변경" });
  await expect(files).toContainText("main.tf");
  await expect(files).toContainText("extra.tf");
  await expect(files).toContainText("README.md");
  const contentResponse = page.waitForResponse((r) => r.url().includes("/lineage/diff/content") && r.status() === 200);
  await files.getByRole("button", { name: "main.tf 내용 보기" }).click();
  const raw = await (await contentResponse).text();
  expect(raw).not.toContain("example-db-password");
  const diff = page.getByRole("region", { name: "main.tf 내용 차이" });
  await expect(diff).toContainText("10.0.0.0/16");
  await expect(diff).toContainText("10.1.0.0/16");
  await expect(diff.locator('[data-kind="del"]').first()).toContainText("10.0.0.0/16");
  await expect(diff.locator('[data-kind="add"]').first()).toContainText("10.1.0.0/16");
  await expect(diff).toContainText("••••");
  await expect(diff).not.toContainText("example-db-password");
  await expect(diff).toContainText("두 버전의 저장 소스에서 읽은 실제 차이입니다");

  // A removed file shows only deletions; collapsing hides the diff again.
  await files.getByRole("button", { name: "README.md 내용 보기" }).click();
  await expect(page.getByRole("region", { name: "README.md 내용 차이" }).locator('[data-kind="add"]')).toHaveCount(0);
  await expect(page.getByRole("region", { name: "README.md 내용 차이" }).locator('[data-kind="del"]').filter({ hasText: "old readme" })).toHaveCount(1);
  await files.getByRole("button", { name: "README.md 내용 보기" }).click();
  await expect(page.getByRole("region", { name: "README.md 내용 차이" })).toHaveCount(0);
});
