/**
 * Design-token snapshot (sub-plan 1.5.2).
 *
 * Guards the constraints that are easy to violate by accident and expensive to
 * notice: a gradient creeping into the surface tokens, motion that ignores
 * `prefers-reduced-motion`, or a status colour with no paired label.
 */

import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

// Vitest rewrites `import.meta.url`, so it is not a file:// URL here.
// `cwd` is the frontend package root for both `pnpm test` and the IDE runner.
const tokens = readFileSync(resolve(process.cwd(), "src/styles/tokens.css"), "utf8");

function token(name: string): string {
  const match = tokens.match(new RegExp(`--${name}:\\s*([^;]+);`));
  if (!match?.[1]) throw new Error(`token --${name} is not declared`);
  return match[1].trim();
}

describe("design tokens", () => {
  it("declares every token the layout and components reference", () => {
    for (const name of [
      "surface-canvas",
      "surface-raised",
      "surface-sunken",
      "border-subtle",
      "border-default",
      "text-primary",
      "text-secondary",
      "text-muted",
      "accent-default",
      "focus-ring-color",
      "focus-ring-width",
      "focus-ring-offset",
      "sidebar-width",
      "header-height",
    ]) {
      expect(() => token(name), name).not.toThrow();
    }
  });

  it("uses no gradients", () => {
    // A gradient is decoration competing with dense data in a work tool.
    expect(tokens).not.toMatch(/linear-gradient|radial-gradient|conic-gradient/);
  });

  it("pairs every status colour with a text label", () => {
    for (const status of [
      "neutral",
      "info",
      "progress",
      "ready",
      "action",
      "success",
      "uncertain",
      "danger",
    ]) {
      expect(() => token(`status-${status}`), status).not.toThrow();
      // A status conveyed by colour alone fails in monochrome and for
      // colour-blind users, so each one carries a label token.
      expect(() => token(`status-${status}-label`), `${status}-label`).not.toThrow();
    }
  });

  it("honours prefers-reduced-motion by removing motion, not shortening it", () => {
    expect(tokens).toContain("@media (prefers-reduced-motion: reduce)");
    const reduced = tokens.slice(tokens.indexOf("@media (prefers-reduced-motion: reduce)"));
    expect(reduced).toMatch(/--duration-fast:\s*0ms/);
    expect(reduced).toMatch(/--duration-normal:\s*0ms/);
  });

  it("defines a dark scheme", () => {
    expect(tokens).toContain("@media (prefers-color-scheme: dark)");
  });

  it("has no gamification tokens", () => {
    // Scan the declarations only: the file's comments legitimately *discuss*
    // these words, and a check that fails on its own documentation is useless.
    const declarations = tokens
      .split("\n")
      .filter((line) => /^\s*--/.test(line))
      .join("\n")
      .toLowerCase();
    for (const word of ["streak", "confetti", "badge", "level-up", "reward", "points"]) {
      expect(declarations, word).not.toContain(word);
    }
  });
});
