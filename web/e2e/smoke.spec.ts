import { expect, test } from "@playwright/test";

const emptyApi: Record<string, unknown> = {
  "/api/v1/nodes": [],
  "/api/v1/events": [],
  "/api/v1/runs": [],
  "/api/v1/projects": [],
  "/api/v1/experiments": [],
  "/api/v1/metric-definitions": [],
  "/api/v1/auth/whoami": { name: "e2e", scope: "write", can_write: true },
};

test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "POST" && url.pathname === "/api/v1/jobs") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ id: "job_e2e", status: "QUEUED" }),
      });
      return;
    }
    const body = url.pathname === "/api/v1/jobs" ? [] : (emptyApi[url.pathname] ?? []);
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
});

test("login reaches the dashboard and sends bearer auth", async ({ page }) => {
  const apiRequests: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/v1/")) {
      apiRequests.push(request.headers().authorization ?? "");
    }
  });

  await page.goto("/");
  await page.getByPlaceholder("token").fill("e2e-token");
  await page.getByRole("button", { name: "Connect" }).click();

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByText("no agents connected")).toBeVisible();
  await expect.poll(() => apiRequests.length).toBeGreaterThan(0);
  expect(apiRequests.every((value) => value === "Bearer e2e-token")).toBe(true);
});

test("submits a CPU training job from the Jobs page", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("gpuctl_token", "e2e-token"));
  let submitted: Record<string, unknown> | undefined;
  await page.route("**/api/v1/jobs", async (route) => {
    if (route.request().method() === "POST") {
      submitted = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ id: "job_e2e", status: "QUEUED" }),
      });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });

  await page.goto("/#/jobs");
  await page.getByRole("button", { name: "+ submit job" }).click();
  await page.getByPlaceholder("my-run").fill("e2e-smoke");
  await page.getByPlaceholder("python train.py --epochs 10").fill("python train.py --epochs 1");
  await page.getByPlaceholder("/path/to/project (on the agent host)").fill("/tmp/training");
  await page.getByText("cpu only").click();
  await page.getByRole("button", { name: "submit job" }).click();

  await expect.poll(() => submitted).toBeTruthy();
  expect(submitted?.name).toBe("e2e-smoke");
  expect(submitted?.command).toEqual(["python", "train.py", "--epochs", "1"]);
  expect(submitted?.resources).toEqual({ gpu: 0, cpu_only: true });
});
