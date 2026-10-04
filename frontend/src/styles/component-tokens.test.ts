/**
 * Component-token guard (plan F1, Task 2).
 *
 * §37 makes `tokens.css` the single source of truth
 * for colour. This test enforces it mechanically:
 * every `.tsx` file under `src/components/ui/` is
 * scanned, and the scan must find no hex colour, no
 * arbitrary colour value, no shadcn semantic class
 * and no `ring-*` utility. Only project token
 * classes are legal.
 *
 * The scanner itself is unit-tested here too, so a
 * clean scan is evidence the check works, not that
 * it is vacuous.
 */

import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import {
  classViolations,
  renderedClassViolations,
  sourceTokenViolations,
} from "@/components/ui/token-classes";

const UI_DIR = resolve(process.cwd(), "src/components/ui");

/** Every implementation `.tsx` file in the UI
 *  library, with its source. Test files are
 *  deliberately excluded from the source scan:
 *  their names and assertions legitimately
 *  mention the classes the guard forbids. They
 *  are still held to the standard — each one
 *  asserts that the classes its component
 *  renders are token classes. */
function uiSources(): Array<{ file: string; source: string }> {
  const files = readdirSync(UI_DIR, {
    recursive: true,
  }).map((file) => String(file));
  return files
    .filter(
      (file) =>
        file.endsWith(".tsx") &&
        !file.endsWith(".test.tsx"),
    )
    .map((file) => ({
      file,
      source: readFileSync(resolve(UI_DIR, file), "utf8"),
    }));
}

describe("component token guard", () => {
  it("scans every UI component and finds only token classes", () => {
    const sources = uiSources();
    // The guard is not vacuous: the library exists.
    expect(sources.length).toBeGreaterThan(0);
    for (const { file, source } of sources) {
      expect(sourceTokenViolations(source), file).toEqual([]);
    }
  });

  it("fails on a hex colour", () => {
    const violations = sourceTokenViolations(
      'const colour = "#fff";',
    );
    expect(violations).toEqual([
      'hex colour "#fff" — use a token',
    ]);
  });

  it("fails on arbitrary colour values", () => {
    for (const className of [
      "bg-[#ffffff]",
      "text-[red]",
      "border-[1px_#000]",
      "hover:bg-[#eee]",
    ]) {
      expect(
        classViolations(className),
        className,
      ).not.toEqual([]);
    }
  });

  it("fails on every shadcn semantic class", () => {
    for (const className of [
      "bg-background",
      "text-foreground",
      "bg-primary",
      "text-primary-foreground",
      "bg-secondary",
      "text-secondary-foreground",
      "bg-muted",
      "text-muted-foreground",
      "text-accent-foreground",
      "text-destructive",
      "bg-destructive",
      "text-destructive-foreground",
      "bg-card",
      "text-card-foreground",
      "bg-popover",
      "text-popover-foreground",
      // Variant prefixes and opacity modifiers must
      // not hide a semantic class.
      "hover:bg-primary/90",
      "focus-visible:text-muted-foreground",
    ]) {
      expect(
        classViolations(className),
        className,
      ).not.toEqual([]);
    }
  });

  it("fails on Tailwind default colours", () => {
    for (const className of [
      "bg-black/80",
      "bg-white",
      "text-red-500",
      "border-slate-200",
      "hover:bg-zinc-100",
    ]) {
      expect(
        classViolations(className),
        className,
      ).not.toEqual([]);
    }
  });

  it("fails on gradients", () => {
    for (const className of [
      "bg-gradient-to-r",
      "from-black",
      "via-white",
      "to-black",
    ]) {
      expect(
        classViolations(className),
        className,
      ).not.toEqual([]);
    }
  });

  it("fails on ring utilities", () => {
    for (const className of [
      "ring",
      "ring-2",
      "ring-ring",
      "ring-offset-2",
      "ring-offset-background",
      "focus-visible:ring-2",
    ]) {
      expect(
        classViolations(className),
        className,
      ).not.toEqual([]);
    }
  });

  it("accepts the project's token classes", () => {
    const violations = renderedClassViolations(
      [
        "bg-canvas",
        "text-primary",
        "bg-raised",
        "bg-sunken",
        "bg-overlay",
        "bg-input",
        "bg-sidebar",
        "bg-surface-hover",
        "border-border",
        "border-border-subtle",
        "border-border-strong",
        "text-secondary",
        "text-muted",
        "text-muted-safe",
        "text-inverted",
        "bg-accent",
        "bg-accent-hover",
        "bg-accent-subtle",
        "text-accent-text",
        "text-status-danger",
        "bg-status-danger-surface",
        "bg-status-action-surface",
        "rounded-md",
        "shadow-sm",
        "hover:bg-surface-hover",
        "disabled:opacity-50",
      ].join(" "),
    );
    expect(violations).toEqual([]);
  });

  it("ignores classes mentioned in comments", () => {
    // Documentation legitimately discusses the classes
    // the guard forbids.
    const source = [
      "/**",
      " * Re-skin map: bg-primary -> bg-accent,",
      " * text-primary-foreground -> text-accent-text.",
      " * Hex example: #ffffff.",
      " */",
      'const className = "bg-canvas text-primary";',
    ].join("\n");
    expect(sourceTokenViolations(source)).toEqual([]);
  });

  it("checks rendered class strings the same way", () => {
    expect(
      renderedClassViolations("bg-raised hover:bg-primary/90"),
    ).toEqual([
      'shadcn semantic class "hover:bg-primary/90" — not a project token',
    ]);
  });
});
