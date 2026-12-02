import { expect, test } from "@playwright/test";
import { makeZip } from "./zip";
import { evidence } from "./helpers/evidence";

// 무결성 불일치는 정상 스택에서 만들 수 없어, 실제로 올린 모듈의 무결성 응답만 시험용으로 바꿔 돌려준다.
// (운영 화면은 응답을 그대로 그린다. 서버 데이터는 바꾸지 않는다.)
test("integrity mismatch drawer: danger alert, blocked download, per-file status", async ({ page }) => {
  test.setTimeout(360000);
  const name = "mismatch-demo";
  await page.goto("/new");
  await page.getByRole("link", { name: "GitHub로 로그인" }).first().click();
  await expect(page.getByRole("button", { name: "계정 메뉴: dev-user" })).toBeVisible();
  await page.getByRole("tab", { name: "zip 파일" }).click();
  await page.locator("#source-zip").setInputFiles({
    name: `${name}.zip`,
    mimeType: "application/zip",
    buffer: makeZip({ "main.tf": 'resource "null_resource" "a" {}\n', "variables.tf": 'variable "x" {}\n', "README.md": "# m" }),
  });
  await page.getByRole("button", { name: "확인", exact: true }).click();
  await expect(page.getByRole("region", { name: "확인 결과" })).toBeVisible({ timeout: 180000 });
  await page.getByLabel("이름", { exact: true }).fill(name);
  await page.getByRole("button", { name: "올리기", exact: true }).click();
  await expect(page.getByText("공개로 등록됨")).toBeVisible({ timeout: 240000 });

  const patch = (info: Record<string, unknown>) => ({
    ...info,
    integrity_status: "MISMATCH",
    mismatched_files: ["main.tf"],
    download_allowed: false,
  });
  await page.route(`**/api/repositories/dev-user/${name}/integrity*`, async (route) => {
    if (route.request().method() !== "GET" || route.request().url().includes("/integrity/files")) return route.fallback();
    const res = await route.fetch();
    await route.fulfill({ response: res, json: patch(await res.json()) });
  });
  await page.goto(`/@dev-user/${name}`);
  await page.getByRole("button", { name: /^무결성 / }).click();
  const drawer = page.getByRole("dialog");
  await expect(drawer.getByRole("alert")).toContainText("원본과 일치하지 않습니다 · 다운로드 차단");
  await expect(drawer.getByRole("alert")).toContainText("main.tf");
  await drawer.getByRole("button", { name: "파일별 해시 확인" }).click();
  await expect(drawer.getByText("변경됨")).toHaveCount(1);
  await expect(drawer.getByText("✓ 일치").first()).toBeVisible();
  await drawer.getByLabel("파일 경로 검색").fill("variables");
  await expect(drawer.getByText("variables.tf")).toBeVisible();
  await expect(drawer.getByText("main.tf", { exact: true })).toHaveCount(0);
  await drawer.getByLabel("파일 경로 검색").fill("");
  await evidence(page, "W9roWw-mismatch");
  await page.keyboard.press("Escape");
  await expect(drawer).toBeHidden();
});
