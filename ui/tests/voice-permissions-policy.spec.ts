import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { chromium, expect, test } from "@playwright/test";

function findRepoRoot(): string {
  // ui/tests/ -> repo root is ../..
  return path.resolve(import.meta.dirname, "..", "..");
}

function getVercelPermissionsPolicy(relPath: string): string {
  const full = path.join(findRepoRoot(), relPath);
  const raw = JSON.parse(fs.readFileSync(full, "utf-8")) as {
    headers?: Array<{ headers?: Array<{ key?: string; value?: string }> }>;
  };
  for (const rule of raw.headers ?? []) {
    for (const hdr of rule.headers ?? []) {
      if (hdr.key === "Permissions-Policy" && hdr.value) {
        return hdr.value;
      }
    }
  }
  throw new Error(`Permissions-Policy missing in ${relPath}`);
}

async function startPolicyServer(policyValue: string): Promise<{ url: string; close: () => Promise<void> }> {
  const server = http.createServer((_req, res) => {
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Permissions-Policy": policyValue,
    });
    res.end("<!doctype html><html><body><h1>Voice Policy Probe</h1></body></html>");
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
  const addr = server.address();
  if (!addr || typeof addr === "string") {
    throw new Error("Failed to bind ephemeral port");
  }
  return {
    url: `http://localhost:${addr.port}/`,
    close: () => new Promise<void>((resolve) => server.close(() => resolve())),
  };
}

test.describe("V-01 Permissions-Policy microphone=(self) E2E", () => {
  test("getUserMedia({audio:true}) succeeds with fake media stream when policy uses vercel/backend microphone=(self) and fails when microphone=()", async () => {
    const policy = getVercelPermissionsPolicy("vercel.json");
    expect(policy).toContain("microphone=(self)");
    expect(policy).toContain("camera=()");
    expect(policy).toContain("geolocation=()");

    const allowedSrv = await startPolicyServer(policy);
    const blockedSrv = await startPolicyServer("geolocation=(), microphone=(), camera=()");
    const browser = await chromium.launch({
      headless: true,
      args: [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
      ],
    });

    try {
      const context = await browser.newContext({ permissions: ["microphone"] });
      const page = await context.newPage();

      await page.goto(allowedSrv.url, { waitUntil: "domcontentloaded" });
      const allowedRes = await page.evaluate(async () => {
        try {
          const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
          const trackCount = stream.getAudioTracks().length;
          stream.getTracks().forEach((t) => t.stop());
          return { ok: true, trackCount };
        } catch (err) {
          return { ok: false, name: (err as Error).name, message: (err as Error).message };
        }
      });
      expect(allowedRes).toEqual({ ok: true, trackCount: 1 });

      await page.goto(blockedSrv.url, { waitUntil: "domcontentloaded" });
      const blockedRes = await page.evaluate(async () => {
        try {
          const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
          stream.getTracks().forEach((t) => t.stop());
          return { ok: true };
        } catch (err) {
          return { ok: false, name: (err as Error).name };
        }
      });
      expect(blockedRes).toEqual({ ok: false, name: "NotAllowedError" });
    } finally {
      await browser.close();
      await allowedSrv.close();
      await blockedSrv.close();
    }
  });
});
