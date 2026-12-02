import { execFileSync } from "node:child_process";
import { test, expect, type Browser, type Page } from "@playwright/test";
import { makeZip } from "./zip";

// #67 items 1–3 against the real isolated API: server-side mirror filter, total count, Medium/Low bar.
const api = process.env.PLAYWRIGHT_API_URL || "http://localhost:8000";
const STAMP = Date.now().toString(36);
const MAIN = [
  'resource "aws_s3_bucket" "logs" {\n  bucket = var.name\n  acl    = "public-read"\n}',
  'output "bucket_id" {\n  value = aws_s3_bucket.logs.id\n}',
].join("\n") + "\n";
const VARIABLES = 'variable "name" {\n  type        = string\n  description = "Bucket name"\n}\n';

async function signedIn(browser: Browser, login: string) {
  const context = await browser.newContext();
  await context.addCookies([{ name: "mg_dev_login", value: login, url: api }]);
  const page = await context.newPage();
  await page.goto("/new");
  await page.getByRole("link", { name: "GitHub로 로그인" }).first().click();
  await expect(page.getByRole("button", { name: `계정 메뉴: ${login}` })).toBeVisible();
  return { context, page };
}

async function publish(page: Page, name: string) {
  await page.goto("/new");
  await page.getByRole("tab", { name: "zip 파일" }).click();
  await page.locator("#source-zip").setInputFiles({
    name: `${name}.zip`,
    mimeType: "application/zip",
    buffer: makeZip({ "main.tf": MAIN, "variables.tf": VARIABLES, "README.md": `# ${name}\n` }),
  });
  await page.getByRole("button", { name: "확인", exact: true }).click();
  await expect(page.getByRole("region", { name: "확인 결과" })).toBeVisible({ timeout: 120000 });
  await page.getByLabel("이름", { exact: true }).fill(name);
  const ack = page.getByLabel("비밀값이 아님을 확인했습니다");
  if (await ack.isVisible()) await ack.check();
  await page.getByRole("button", { name: "올리기", exact: true }).click();
  await expect(page.getByText("공개로 등록됨")).toBeVisible({ timeout: 240000 });
}

function markAsMirror(login: string) {
  // 미러 계정은 서비스가 만든 시스템 계정이다. 격리 DB에서만 시험용으로 표시를 바꾼다.
  execFileSync(
    "docker",
    ["compose", "-p", "module-guard-e2e", "-f", "docker-compose.e2e.yml", "exec", "-T", "postgres",
      "psql", "-U", "postgres", "-d", "terraform_intelligence", "-c",
      `UPDATE users SET is_system = true WHERE login = '${login}'`],
    { encoding: "utf8", timeout: 60000 },
  );
}

test("explore: the 미러 제외 chip filters on the server, the total follows, cards show Medium/Low", async ({ browser, page }) => {
  test.setTimeout(600000);
  const own = `eo-${STAMP}`;
  const mirrored = `mi-${STAMP}`;
  const owner = await signedIn(browser, `explore-owner-${STAMP}`);
  await publish(owner.page, own);
  const mirror = await signedIn(browser, `mirror-e2e-${STAMP}`);
  await publish(mirror.page, mirrored);
  markAsMirror(`mirror-e2e-${STAMP}`);

  await page.goto(`/explore?q=${STAMP}`);
  const card = (name: string) => page.locator("article", { has: page.locator(`a[title="${name}"]`) });
  await expect(card(own)).toBeVisible();
  await expect(card(mirrored)).toContainText("미러");
  await expect(page.getByText("전체 2개")).toBeVisible();

  const chip = page.getByRole("button", { name: "미러 제외", exact: true });
  await expect(chip).toHaveAttribute("aria-pressed", "false");
  await chip.click();
  await expect(page).toHaveURL(/mirror=exclude/);
  await expect(chip).toHaveAttribute("aria-pressed", "true");
  await expect(card(own)).toBeVisible();
  await expect(card(mirrored)).toHaveCount(0);
  await expect(page.getByText("전체 1개")).toBeVisible();
  // The filter lives in the address: reload keeps it.
  await page.reload();
  await expect(page.getByRole("button", { name: "미러 제외", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(card(mirrored)).toHaveCount(0);

  // A completed scan reports Medium/Low rule kinds, drawn in the same bar as Critical/High.
  await expect(
    card(own).getByRole("img", { name: /Critical \d+종, High \d+종, Medium \d+종, Low \d+종/ }),
  ).toBeVisible();

  await page.getByRole("button", { name: "미러 제외", exact: true }).click();
  await expect(page).not.toHaveURL(/mirror=/);
  await expect(card(mirrored)).toBeVisible();
  await expect(page.getByText("전체 2개")).toBeVisible();

  // Mirrors only (address-only mode).
  await page.goto(`/explore?q=${STAMP}&mirror=only`);
  await expect(card(mirrored)).toBeVisible();
  await expect(card(own)).toHaveCount(0);
  await expect(page.getByText("전체 1개")).toBeVisible();
  await owner.context.close();
  await mirror.context.close();
});
