/**
 * Bundle budget gate, run by `pnpm build`.
 *
 * Two assertions:
 *
 *  1. The initial bundle - the chunks `index.html`
 *     loads on first paint - stays under the budget.
 *     Pages are route-level code-split, so the
 *     initial bundle carries only the shell, the
 *     router and the shared libraries.
 *
 *  2. Code splitting actually happened: the build
 *     emits many chunks, not one monolith. A
 *     regression here means a page got statically
 *     imported into the entry chunk again.
 *
 * Sizes are gzip, matching what `vite build`
 * reports.
 */

import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(root, "dist");

/** The initial bundle budget: 200 KB gzipped. */
const INITIAL_BUDGET_BYTES = 200 * 1024;

/** Route-level splitting must produce at least this many chunks. */
const MIN_CHUNKS = 10;

const html = readFileSync(join(dist, "index.html"), "utf8");
const entrySrcs = [...html.matchAll(/<script[^>]+src="([^"]+)"/g)].map(
    (match) => match[1],
);

let initialBytes = 0;
for (const src of entrySrcs) {
    const file = join(dist, src.replace(/^\//, ""));
    initialBytes += gzipSync(readFileSync(file)).length;
}

const chunks = readdirSync(join(dist, "assets")).filter((file) => file.endsWith(".js"));

const kb = (bytes) => `${(bytes / 1024).toFixed(1)} KB`;

let failed = false;

if (initialBytes > INITIAL_BUDGET_BYTES) {
    console.error(
        `bundle budget exceeded: initial bundle is ${kb(initialBytes)} gzipped, budget is ${kb(INITIAL_BUDGET_BYTES)}`,
    );
    failed = true;
} else {
    console.log(
        `bundle budget ok: initial bundle ${kb(initialBytes)} gzipped (budget ${kb(INITIAL_BUDGET_BYTES)})`,
    );
}

if (chunks.length < MIN_CHUNKS) {
    console.error(
        `code splitting regressed: only ${chunks.length} JS chunks (expected at least ${MIN_CHUNKS}); a page is probably statically imported into the entry chunk`,
    );
    failed = true;
} else {
    console.log(`code splitting ok: ${chunks.length} JS chunks (minimum ${MIN_CHUNKS})`);
}

if (failed) process.exit(1);
