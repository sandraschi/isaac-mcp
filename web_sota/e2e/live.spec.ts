import { expect, test } from "@playwright/test";

// With ISAAC_LIVE=1 this drives a real Isaac session through the page. Without it, only
// the page's "off" state is checked, and nothing is started.
const LIVE = process.env.ISAAC_LIVE === "1";
const API = "http://127.0.0.1:11049/api/session";

test("the page offers to start Isaac when it is off", async ({ page }) => {
  test.skip(LIVE, "covered by the live run");
  await page.goto("/live");
  await expect(page.getByTestId("viewport-page")).toBeVisible();
  await expect(
    page.getByTestId("session-start").or(page.getByTestId("session-stop")),
  ).toBeVisible({ timeout: 15000 });
});

test("start, watch, move a robot, drop a ball, stop", async ({
  page,
  request,
}) => {
  test.skip(!LIVE, "needs a real Isaac Sim (ISAAC_LIVE=1)");
  test.setTimeout(240000);
  const state = await (await request.get(API)).json();
  test.skip(!["off", "crashed"].includes(state.state), "a session is in use");
  const joint = async (name: string) =>
    (await (await request.post(`${API}/do/robot_state`, { data: {} })).json())
      .joints[name].position as number;

  await page.setViewportSize({ width: 1600, height: 950 });
  await page.goto("/live");
  await page.getByTestId("session-start").click();
  await expect(page.getByTestId("open-saschibot_sim")).toBeVisible({
    timeout: 120000,
  });
  try {
    await page.getByTestId("open-saschibot_sim").click();
    await expect(page.getByTestId("robot-panel")).toBeVisible({
      timeout: 30000,
    });
    const picture = page.getByTestId("live-picture");
    await expect
      .poll(() => picture.evaluate((i: HTMLImageElement) => i.naturalWidth), {
        timeout: 60000,
      })
      .toBe(960);

    const before = await joint("left_elbow");
    await page.getByTestId("joint-left_elbow").focus();
    for (let i = 0; i < 60; i++) await page.keyboard.press("ArrowRight");
    await expect
      .poll(async () => Math.abs((await joint("left_elbow")) - before), {
        timeout: 15000,
      })
      .toBeGreaterThan(0.3);

    const camera = async () =>
      (await (await request.get(API)).json()).camera.eye as number[];
    const eye = await camera();
    const box = await page.getByTestId("live-view").boundingBox();
    if (!box) throw new Error("the live view is not on the page");
    await page.mouse.move(box.x + 300, box.y + 200);
    await page.mouse.down();
    await page.mouse.move(box.x + 420, box.y + 230, { steps: 8 });
    await page.mouse.up();
    await expect
      .poll(async () => Math.abs((await camera())[0] - eye[0]))
      .toBeGreaterThan(0.1);
    await page.waitForTimeout(1500);
    await page.screenshot({ path: "test-results/live-robot.png" });

    await page.getByTestId("tab-Add").click();
    await page.getByTestId("add-ball").click();
    await expect(page.getByTestId("library")).toContainText("Unitree", {
      timeout: 30000,
    });
    await page.screenshot({ path: "test-results/live-add.png" });
    await page.getByTestId("tab-Stage").click();
    await expect(page.getByTestId("stage-tree")).toContainText("Ball");
    await page.waitForTimeout(2000);
    await page.screenshot({ path: "test-results/live-stage.png" });
    await page.getByTestId("robot-stop").click();
    await expect(page.getByTestId("viewport-note")).toBeHidden();
  } finally {
    await page.getByTestId("session-stop").click();
    await expect(page.getByTestId("session-start")).toBeVisible({
      timeout: 60000,
    });
  }
});
