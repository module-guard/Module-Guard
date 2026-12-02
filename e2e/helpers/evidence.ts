import type { Page } from "@playwright/test";

/**
 * QA 증거 캡처: EVIDENCE_DIR가 있을 때만 현재 화면을 1440·768·390에서 저장한다.
 * 단언은 하지 않으며, 테스트가 이미 만든 실제 상태를 그대로 찍는다.
 */
export async function evidence(page: Page, name: string) {
  const dir = process.env.EVIDENCE_DIR;
  if (!dir) return;
  const original = page.viewportSize();
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${dir}/${name}-${width}.png`, fullPage: true });
  }
  if (original) await page.setViewportSize(original);
}
