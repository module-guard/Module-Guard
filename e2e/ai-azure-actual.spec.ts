import { test, expect } from "@playwright/test";
import { readFileSync, writeFileSync } from "node:fs";

test.skip(
  process.env.AI_AZURE_LOCAL_E2E !== "1",
  "Explicit local Azure OCI test only",
);

test("Azure analysis reaches the UI and survives reload", async ({
  page,
  context,
}) => {
  test.setTimeout(180_000);
  const config = JSON.parse(
    readFileSync(process.env.AI_AZURE_E2E_CONFIG!, "utf8"),
  );
  await context.addCookies([
    {
      name: "mg_session",
      value: config.cookie,
      url: "http://localhost:3198",
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  await page.goto(`/@alice/repo/scans/${config.scan}`);
  const panel = page.getByRole("region", { name: "AI 보안 분석" });
  const response = page.waitForResponse(
    (r) => r.url().endsWith("/ai-analyses") && r.request().method() === "POST",
  );
  await panel.getByRole("button", { name: "AI 분석 시작" }).click();
  const posted = await response;
  expect(posted.status()).toBe(202);
  const data = await posted.json();
  expect(data.mode).toBe("AZURE");
  writeFileSync(
    config.response,
    JSON.stringify({ id: data.id, job_id: data.job_id }),
  );
  await expect(panel.getByRole("status")).toHaveText(/COMPLETED/, {
    timeout: 130_000,
  });
  await expect(panel.getByText(/실행 방식:.*AZURE/)).toBeVisible();
  await page.reload();
  await expect(panel.getByRole("status")).toHaveText(/COMPLETED/, {
    timeout: 30_000,
  });
  await expect(panel.getByText(/실행 방식:.*AZURE/)).toBeVisible();
});
