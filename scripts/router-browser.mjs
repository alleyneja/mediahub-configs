#!/usr/bin/env bun
// Open the ARRIS SBG8300 (a modem in bridge mode since 2026-12-16; the router is the Flint 2) in a headless browser. Read-only: it never submits a settings form.
// Saving on the router needs a CAPTCHA, so changes are made by a person.
// The router uses a certificate from ARRIS's own CA, so we trust exactly its public key and nothing else.
// Usage: bun scripts/router-browser.mjs <outdir>
//   Saves a screenshot and the list of links/fields for the page reached. Login comes from ~/.router.env
//   (ROUTER_USER=, ROUTER_PASSWORD=), never from this repo.
const { chromium } = await import(`${process.env.HOME}/.claude/skills/gstack/node_modules/playwright/index.mjs`);
import { existsSync, readFileSync } from "node:fs";

const PIN = "6EFRGU8zKlLNP5ndu4kdT1AK1AM2iPDB6VQLKD7cme4=";
const out = process.argv[2] ?? ".";
const envFile = `${process.env.HOME}/.router.env`;
const env = existsSync(envFile)
  ? Object.fromEntries(readFileSync(envFile, "utf8").split("\n").filter((l) => l.includes("=")).map((l) => [l.slice(0, l.indexOf("=")).trim(), l.slice(l.indexOf("=") + 1).trim()]))
  : {};

const browser = await chromium.launch({ chromiumSandbox: true, args: [`--ignore-certificate-errors-spki-list=${PIN}`] });
const page = await browser.newPage();
const dump = async (name) => {
  await page.screenshot({ path: `${out}/${name}.png`, fullPage: true });
  const items = await page.$$eval("a[href], input, select, button", (els) =>
    els.map((e) => [e.tagName.toLowerCase(), e.type ?? "", e.name || e.id || "", (e.innerText || "").trim().slice(0, 40), e.getAttribute("href") ?? ""].join(" | ")));
  console.log(`== ${name}: ${page.url()}\n${items.join("\n")}`);
};
try {
  await page.goto("https://192.168.100.1/", { waitUntil: "networkidle", timeout: 30000 });
  await dump("login");
  if (!env.ROUTER_PASSWORD) {
    console.log("No login in ~/.router.env: stopping at the login page.");
  } else {
    // The router claims every modern browser is "unsupported" and covers the page with a notice.
    const close = page.locator("#unsupported_browser_button");
    if (await close.isVisible()) await close.click();
    await page.fill("input[name=username]", env.ROUTER_USER ?? "");
    await page.fill("input[name=password]", env.ROUTER_PASSWORD);
    await Promise.all([page.waitForLoadState("networkidle"), page.click("input[type=submit]")]);
    await page.waitForTimeout(5000);
    // Only one session is allowed. If one is open the router asks whether to end it.
    const takeover = page.locator("#popup_ok");
    if (await takeover.isVisible().catch(() => false)) { await takeover.click(); await page.waitForTimeout(8000); }
    await dump("after-login");
    console.log("PAGE TEXT:", (await page.innerText("body")).replace(/\n+/g, " / ").slice(0, 900));
    // Further pages can be named on the command line; they are only opened and read.
    for (const path of process.argv.slice(3)) {
      // The router rejects pages opened without a referrer ("Please Login First"), so navigate like a click.
      await page.evaluate((p) => { location.href = p; }, path);
      await page.waitForTimeout(6000);
      await page.waitForTimeout(2000);
      await dump(path.replace(/\W+/g, "-"));
      console.log("PAGE TEXT:", (await page.innerText("body")).replace(/\n+/g, " / ").slice(0, 1800));
    }
  }
} finally {
  // Log out so the next run (or a person) is not blocked by a leftover session.
  await page.locator("#logout").click({ timeout: 3000 }).then(() => page.waitForTimeout(1000)).catch(() => {});
  await browser.close();
}
