import { execFileSync } from "node:child_process";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, test } from "vitest";

test("production output excludes fixture modules and the mock worker", () => {
  const output = mkdtempSync(join(tmpdir(), "job-agent-production-"));
  try {
    execFileSync(
      process.execPath,
      [
        resolve("node_modules/vite/bin/vite.js"),
        "build",
        "--mode",
        "production",
        "--outDir",
        output,
      ],
      { stdio: "pipe" },
    );
    const files = readdirSync(output, { recursive: true }).map(String);
    expect(files).not.toContain("mockServiceWorker.js");
    const sources = files
      .filter((file) => file.endsWith(".js.map"))
      .flatMap((file) => {
        const map = JSON.parse(readFileSync(join(output, file), "utf8")) as {
          sources: string[];
        };
        return map.sources;
      });
    expect(sources.length).toBeGreaterThan(0);
    expect(
      sources.filter((source) => /\/src\/test\/|\/msw\/|@mswjs/.test(source)),
    ).toEqual([]);
  } finally {
    rmSync(output, { recursive: true, force: true });
  }
}, 60_000);
