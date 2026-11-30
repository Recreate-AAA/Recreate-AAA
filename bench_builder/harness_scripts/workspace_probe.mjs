// Harness-only capability probe for the exact-root shell sandbox.
//
// The sandbox denies every host path outside the candidate workspace, so the
// backend has to prove *before* the model starts that the vendored Node build
// runs, that the vendored Chromium launches, and whether a loopback listener is
// possible.  One JSON object is printed on the last stdout line.

import { createRequire } from "node:module";
import { createServer } from "node:http";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const toolchainRoot = process.env.GBB_TOOLCHAIN_ROOT || "";
const result = {
  node_exec: true,
  node_version: process.versions.node,
  browser_exec: false,
  browser_error: null,
  screenshot_bytes: 0,
  webgl: false,
  loopback: false,
  loopback_error: null,
  workspace_write: false,
};

function short(error) {
  return String((error && error.message) || error).slice(0, 300);
}

async function probeLoopback() {
  const server = createServer((_request, response) => response.end("gbb"));
  try {
    const port = await new Promise((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", () => resolve(server.address().port));
    });
    const response = await fetch(`http://127.0.0.1:${port}/`);
    result.loopback = response.ok && (await response.text()) === "gbb";
  } catch (error) {
    result.loopback = false;
    result.loopback_error = short(error);
  } finally {
    server.close();
  }
}

async function probeBrowser() {
  const require = createRequire(pathToFileURL(join(toolchainRoot, "node_modules", "gbb.cjs")));
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({
    executablePath: process.env.GBB_CHROMIUM_EXECUTABLE || undefined,
    args: [
      "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding",
      "--disable-backgrounding-occluded-windows",
      "--enable-webgl",
      "--enable-unsafe-swiftshader",
      "--ignore-gpu-blocklist",
    ],
  });
  try {
    const context = await browser.newContext({ viewport: { width: 320, height: 180 } });
    const page = await context.newPage();
    await page.setContent("<html><body><canvas id='probe' width='64' height='64'></canvas></body></html>");
    result.webgl = await page.evaluate(() => {
      const canvas = document.getElementById("probe");
      return Boolean(canvas.getContext("webgl2") || canvas.getContext("webgl"));
    });
    const screenshot = await page.screenshot();
    result.screenshot_bytes = screenshot.length;
    result.browser_exec = screenshot.length > 0;
  } finally {
    await browser.close();
  }
}

async function probeWorkspaceWrite() {
  const { mkdtemp, writeFile, readFile, rm } = await import("node:fs/promises");
  const directory = await mkdtemp(join(process.cwd(), ".harness-probe-"));
  try {
    const marker = join(directory, "marker.txt");
    await writeFile(marker, "gbb", "utf8");
    result.workspace_write = (await readFile(marker, "utf8")) === "gbb";
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

await probeLoopback();
try {
  await probeWorkspaceWrite();
} catch (error) {
  result.workspace_write = false;
}
try {
  await probeBrowser();
} catch (error) {
  result.browser_exec = false;
  result.browser_error = short(error);
}
console.log(JSON.stringify(result));
