import { writeFileSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

// The README GIF: sign in, build a trade, get the ruling, its arguments and playoff odds.
const OUT = path.join(__dirname, "frames");

test("record the README demo", async ({ page }) => {
  rmSync(OUT, { recursive: true, force: true });
  mkdirSync(OUT, { recursive: true });
  const frames: { file: string; ms: number }[] = [];
  const shot = async (ms: number) => {
    const file = `${String(frames.length).padStart(3, "0")}.png`;
    await page.screenshot({ path: path.join(OUT, file) });
    frames.push({ file, ms });
  };
  const settle = (p: Page) => p.waitForTimeout(250);
  // Hide Next's dev-mode badge.
  await page.addInitScript(() => {
    addEventListener("DOMContentLoaded", () => {
      const s = document.createElement("style");
      s.textContent = "nextjs-portal { display: none !important; }";
      document.head.appendChild(s);
    });
  });

  await page.goto("/court");
  await expect(page).toHaveURL(/\/login/);
  await expect(page.getByLabel("League passphrase")).toBeVisible();
  await settle(page);
  await shot(900);
  const pass = page.getByLabel("League passphrase");
  for (const part of ["e2e-", "passph", "rase"]) {
    await pass.pressSequentially(part);
    await shot(250);
  }
  await page.getByRole("button", { name: "Enter" }).click();
  await expect(page).toHaveURL(/\/court/);
  await expect(page.getByLabel("Which team is yours?")).toBeVisible();
  await settle(page);
  await shot(1100);

  const league = await page.evaluate(() => fetch("/api/leagues/fixture").then((r) => r.json()));
  const owner = (name: string) =>
    league.teams.find((t: { players: { name: string }[] }) => t.players.some((p) => p.name === name));
  await page.getByLabel("Which team is yours?").selectOption(String(owner("Marvin Harrison Jr.").roster_id));
  await settle(page);
  await shot(800);
  await page.getByRole("button", { name: /Marvin Harrison Jr\./ }).click();
  await shot(600);
  await page.getByRole("button", { name: /Dalton Kincaid/ }).click();
  await shot(600);
  await page.getByLabel("Trade with").selectOption(String(owner("MarShawn Lloyd").roster_id));
  await settle(page);
  await shot(700);
  await page.getByRole("button", { name: /MarShawn Lloyd/ }).click();
  await shot(1200);
  await page.getByRole("button", { name: "Evaluate" }).click();

  await expect(page.getByRole("img", { name: "Verdict: Reject" })).toBeVisible();
  // The stamp lands (320 ms), then the deltas count up (700 ms): a few frames of it.
  for (let i = 0; i < 6; i++) {
    await shot(120);
    await page.waitForTimeout(80);
  }
  await page.waitForTimeout(900);
  await shot(2600);
  await expect(page.getByRole("status").filter({ hasText: "Arguments loaded" })).toHaveCount(1);
  const panel = page.getByRole("region", { name: "Playoff odds" });
  await expect(panel).toContainText("→", { timeout: 30_000 });
  // Scroll down in steps so the arguments and odds read as one page.
  const height = await page.evaluate(() => document.body.scrollHeight - innerHeight);
  for (let y = 300; y < height; y += 300) {
    await page.evaluate((top) => scrollTo({ top }), y);
    await settle(page);
    await shot(y + 300 >= height ? 1500 : 900);
  }
  await panel.scrollIntoViewIfNeeded();
  await settle(page);
  await shot(3200);

  writeFileSync(path.join(OUT, "frames.json"), JSON.stringify(frames, null, 1));
});
