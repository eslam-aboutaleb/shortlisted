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

/** Declarations only: a comment may legitimately mention a token's name. */
const declarationsOnly = tokens.replace(/\/\*[\s\S]*?\*\//g, "");

/** Read a token from the light `:root` block only, ignoring comments. */
function token(name: string): string {
  const light = declarationsOnly.slice(0, declarationsOnly.indexOf("@media"));
  const match = light.match(new RegExp(`--${name}:\\s*([^;]+);`));
  if (!match?.[1]) throw new Error(`token --${name} is not declared`);
  return match[1].trim();
}

/** The §37 palette, verbatim. These are the spec's values, not a theme. */
const SPEC_37_TOKENS: Record<string, string> = {
  background: "#ffffff",
  surface: "#f7f7f8",
  "surface-hover": "#f0f0f1",
  border: "#e5e5e5",
  "text-primary": "#2f2f2f",
  "text-secondary": "#6b6b6b",
  "text-muted": "#8e8e8e",
  "input-background": "#ffffff",
  "sidebar-background": "#f7f7f8",
};

describe("design tokens", () => {
  it("declares every token the layout and components reference", () => {
    for (const name of [
      "background",
      "surface",
      "surface-hover",
      "border",
      "border-subtle",
      "border",
      "text-primary",
      "text-secondary",
      "text-muted",
      "input-background",
      "sidebar-background",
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

  it("matches the spec section 37 palette exactly", () => {
    // §37 gave these as "suggested design tokens". They were implemented
    // verbatim, so a drift here is a drift from the spec rather than a taste
    // change.
    for (const [name, expected] of Object.entries(SPEC_37_TOKENS)) {
      expect(token(name), name).toBe(expected);
    }
  });

  it("is light by default, with dark as an os accommodation", () => {
    // §37: "primarily white/light interface".
    expect(token("background")).toBe("#ffffff");
    expect(tokens.indexOf("@media (prefers-color-scheme: dark)")).toBeGreaterThan(
      tokens.indexOf("--background: #ffffff"),
    );
  });

  it("keeps small muted text at WCAG AA contrast", () => {
    // §37's --text-muted is #8e8e8e, which measures 3.06:1 on --surface and
    // fails AA below 18.66px. It is kept verbatim for large text and decoration;
    // small text uses --text-muted-safe, the lightest grey that clears 4.5:1 on
    // every §37 background.
    const relativeLuminance = (hex: string): number => {
      const channels = [1, 3, 5].map((offset) => {
        const raw = parseInt(hex.slice(offset, offset + 2), 16) / 255;
        return raw <= 0.04045 ? raw / 12.92 : ((raw + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * channels[0]! + 0.7152 * channels[1]! + 0.0722 * channels[2]!;
    };
    const ratio = (a: string, b: string): number => {
      const [l1, l2] = [relativeLuminance(a), relativeLuminance(b)];
      const [hi, lo] = l1 > l2 ? [l1, l2] : [l2, l1];
      return (hi + 0.05) / (lo + 0.05);
    };

    const safe = token("text-muted-safe");
    for (const background of ["#ffffff", "#f7f7f8", "#f0f0f1"]) {
      expect(ratio(safe, background), `${safe} on ${background}`).toBeGreaterThanOrEqual(
        4.5,
      );
    }
    // And the guard that keeps the spec value honest about its own limit.
    expect(ratio("#8e8e8e", "#f7f7f8")).toBeLessThan(4.5);
  });

  it("keeps shadows subtle per section 37", () => {
    // "small shadows only when necessary" - two levels, low opacity.
    expect(tokens.match(/--shadow-[a-z]+:/g) ?? []).toHaveLength(2);
    expect(token("shadow-sm")).toMatch(/0\.06\)/);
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
    const reduced = tokens.slice(
      tokens.indexOf("@media (prefers-reduced-motion: reduce)"),
    );
    expect(reduced).toMatch(/--duration-fast:\s*0ms/);
    expect(reduced).toMatch(/--duration-normal:\s*0ms/);
  });

  it("defines a dark scheme", () => {
    expect(tokens).toContain("@media (prefers-color-scheme: dark)");
  });

  it("has no gamification tokens", () => {
    // Scan the declarations only: the file's comments legitimately *discuss*
    // these words, and a check that fails on its own documentation is useless.
    const declarations = declarationsOnly
      .split("\n")
      .filter((line) => /^\s*--/.test(line))
      .join("\n")
      .toLowerCase();
    for (const word of ["streak", "confetti", "badge", "level-up", "reward", "points"]) {
      expect(declarations, word).not.toContain(word);
    }
  });
});
