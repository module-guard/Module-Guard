import { test, expect, type Page } from "@playwright/test";
import { makeZip } from "./zip";
import { evidence } from "./helpers/evidence";

// pen.dev 디자인 적용(#65)의 인터랙션 회귀. 실제 격리 DB·API 와 실제 업로드·검사를 쓴다.
const MAIN = [
  'resource "aws_s3_bucket" "logs" {\n  bucket = var.name\n  acl    = "public-read"\n}',
  'output "bucket_id" {\n  value = aws_s3_bucket.logs.id\n}',
].join("\n") + "\n";
const VARIABLES = 'variable "name" {\n  type        = string\n  description = "Bucket name"\n}\n';

async function publish(page: Page) {
  await page.goto("/new");
  await page.getByRole("link", { name: "GitHub로 로그인" }).first().click();
  await expect(page.getByRole("button", { name: "계정 메뉴: dev-user" })).toBeVisible();
  await page.getByRole("tab", { name: "zip 파일" }).click();
  await page.locator("#source-zip").setInputFiles({
    name: "ui-interactions.zip",
    mimeType: "application/zip",
    buffer: makeZip({ "main.tf": MAIN, "variables.tf": VARIABLES, "README.md": "# x\n" }),
  });
  await page.getByRole("button", { name: "확인", exact: true }).click();
  await expect(page.getByRole("region", { name: "확인 결과" })).toBeVisible({ timeout: 60000 });
  await page.getByLabel("이름", { exact: true }).fill("ui-interactions");
  const ack = page.getByLabel("비밀값이 아님을 확인했습니다");
  if (await ack.isVisible()) await ack.check();
  await page.getByRole("button", { name: "올리기", exact: true }).click();
  await expect(page.getByText("공개로 등록됨")).toBeVisible({ timeout: 180000 });
}

test("scan detail: heatmap cell filters the rule list, Sankey node filters flows, table views exist", async ({ page }) => {
  test.setTimeout(300000);
  await publish(page);
  // 차트 로딩 상태(디자인 gjOYt): 응답을 잠시 늦춰 골격 카드가 보이고, 끝나면 같은 자리에 실제 히트맵이 나타난다.
  await page.route("**/api/scans/*/findings/summary*", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    await route.continue();
  });
  await page.getByRole("button", { name: /^보안 설정/ }).click();
  const loading = page.getByRole("status", { name: "차트 로딩" });
  await expect(loading).toBeVisible();
  await evidence(page, "gjOYt-chart-loading");
  await page.unroute("**/api/scans/*/findings/summary*");
  await expect(loading).toBeHidden({ timeout: 30000 });
  const heat = page.getByRole("region", { name: "규칙 × 파일 히트맵" });
  await expect(heat).toBeVisible();
  const cell = heat.getByRole("button", { name: /^CKV_AWS_\d+ main\.tf [1-9]/ }).first();
  await cell.click();
  // 칸을 누르면 그 규칙으로 Rule ID 필터가 걸린다.
  await expect(page.getByLabel("Rule ID 필터")).toHaveValue(/^CKV_AWS_\d+$/);
  await heat.getByRole("button", { name: "표로 보기" }).click();
  await expect(heat.getByRole("table")).toContainText("main.tf");

  // #67 item 5: the Sankey comes from the server's chain summary; the client no longer downloads pages of 50 flows.
  const pagedFlows: string[] = [];
  page.on("request", (r) => {
    if (/\/api\/scans\/[^/]+\/flows\?/.test(r.url()) && /[?&]limit=50(&|$)/.test(r.url())) pagedFlows.push(r.url());
  });
  const flowSummary = page.waitForResponse((r) => r.url().includes("/flow-summary") && r.status() === 200);
  await page.getByRole("button", { name: /^데이터/ }).click();
  const chains = await (await flowSummary).json();
  expect(chains.total_flows).toBeGreaterThan(0);
  expect(chains.links.length).toBeGreaterThan(0);
  const sankey = page.getByRole("region", { name: "데이터 흐름 Sankey" });
  await expect(sankey).toContainText("서버가 이 조건의 모든 흐름을 이어 붙인 값입니다");
  expect(pagedFlows).toEqual([]);
  await expect(sankey.getByRole("img")).toBeVisible();
  // 노드를 누르면 흐름 목록의 Source 필터가 그 묶음으로 걸린다.
  await sankey.getByRole("button", { name: /^var\.\* \d+/ }).first().click();
  await expect(page.getByLabel("Flow source")).toHaveValue(/^var\./);
  // 필터를 지우면 전체 흐름의 Sankey 로 돌아온다.
  await page.getByLabel("Flow source").fill("");
  await expect(sankey.getByRole("img")).toBeVisible();
  await sankey.getByRole("button", { name: "표로 보기" }).click();
  await expect(sankey.getByRole("table")).toContainText("출발 → 경유");
});

// 위 테스트가 올린 모듈을 쓰므로 이 파일 안에서는 순서대로 실행된다(workers 1).
test("module page: version table, reputation axis chips, use-tab filters", async ({ page }) => {
  test.setTimeout(240000);
  await page.goto("/home");
  await page.getByRole("link", { name: "GitHub로 로그인" }).last().click();
  await expect(page.getByRole("button", { name: "계정 메뉴: dev-user" })).toBeVisible();
  await page.goto("/@dev-user/ui-interactions?tab=versions");
  await page.getByRole("button", { name: "표로 보기" }).click();
  await expect(page.getByRole("table", { name: "버전별 탐지 표" })).toContainText("v1");

  await page.goto("/@dev-user/ui-interactions?tab=versions&view=reputation");
  await page.getByRole("button", { name: "공개 평판 근거 수집" }).click();
  const region = page.getByRole("region", { name: "평판 근거" });
  await expect(region.getByRole("group", { name: "평가 영역" })).toBeVisible({ timeout: 60000 });
  await region.getByRole("button", { name: "보안 운영" }).click();
  await expect(region.getByRole("button", { name: "보안 운영" })).toHaveAttribute("aria-pressed", "true");
  await expect(region.getByRole("button", { name: "다음 이력" })).toBeVisible();

  await page.goto("/@dev-user/ui-interactions?tab=use");
  await expect(page.getByRole("progressbar", { name: "필수 입력 진행률" })).toHaveAttribute("aria-valuenow", "0");
  await page.locator("#use-name").fill("my-bucket");
  await expect(page.getByRole("progressbar", { name: "필수 입력 진행률" })).toHaveAttribute("aria-valuenow", "1");
});

test("status popover closes on Escape; mobile menu and use-tab bottom sheet work", async ({ page }) => {
  test.setTimeout(120000);
  await page.goto("/explore");
  await page.getByRole("button", { name: /^시스템 상태/ }).click();
  await expect(page.getByRole("dialog", { name: "시스템 상태" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog", { name: "시스템 상태" })).toHaveCount(0);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/@dev-user/ui-interactions?tab=use");
  await page.getByRole("button", { name: "메뉴 열기" }).click();
  await expect(page.getByRole("navigation", { name: "주 메뉴" }).getByRole("link", { name: "탐색" })).toBeVisible();
  await page.getByRole("button", { name: "메뉴 닫기" }).click();
  await page.getByRole("button", { name: "코드 미리보기" }).click();
  await expect(page.getByRole("dialog", { name: "코드 미리보기" }).getByLabel("main.tf", { exact: true })).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
});
