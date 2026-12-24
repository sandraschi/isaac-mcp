import { expect, test } from "@playwright/test";

// The kick-out endpoint is always intercepted here: this test must never unload a
// model or close a program on the machine it runs on.
test("GPU page shows the card and closes nothing without a confirmation", async ({
  page,
}) => {
  let freeCalls = 0;
  await page.route("**/api/gpu/free", (route) => {
    freeCalls += 1;
    return route.fulfill({
      json: {
        success: true,
        freed_mib: 0,
        fits: false,
        unloaded: [],
        ended: [],
        refused: [],
      },
    });
  });

  await page.goto("/gpu");
  await expect(page.getByTestId("gpu-page")).toBeVisible();
  await expect(
    page.getByTestId("gpu-verdict").or(page.getByTestId("gpu-absent")),
  ).toBeVisible({ timeout: 45000 });

  if (await page.getByTestId("gpu-absent").isVisible()) {
    test.info().annotations.push({
      type: "note",
      description: "no NVIDIA GPU on this machine",
    });
    return;
  }

  await expect(page.getByTestId("gpu-name")).toContainText(/\S/);
  await expect(page.getByTestId("gpu-free")).toContainText("GB free");
  await expect(page.getByTestId("gpu-chip")).toBeVisible({ timeout: 20000 });

  const closeButton = page.getByTestId("gpu-end");
  await expect(closeButton).toBeDisabled();

  const boxes = page.locator(
    '[data-testid="gpu-holders"] input[type="checkbox"]:enabled',
  );
  if ((await boxes.count()) > 0) {
    await boxes.first().check();
    await expect(closeButton).toBeEnabled();
    await closeButton.click();
    await expect(page.getByTestId("gpu-confirm")).toBeVisible();
    expect(freeCalls).toBe(0);
    await page.getByTestId("gpu-confirm-cancel").click();
    await expect(page.getByTestId("gpu-confirm")).toBeHidden();
  }
  expect(freeCalls).toBe(0);

  await page.screenshot({ path: "test-results/gpu-page.png", fullPage: true });
});
