#!/usr/bin/env bun
// Open the home router (ARRIS SBG8300) in a headless browser. Read-only: it never submits a settings form.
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
  await page.goto("https://192.168.0.1/", { waitUntil: "networkidle", timeout: 30000 });
  await dump("login");
  if (!env.ROUTER_PASSWORD) console.log("No login in ~/.router.env: stopping at the login page.");
} finally {
  await browser.close();
}
