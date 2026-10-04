/**
 * Token-class guard — the mechanical check behind §37's
 * "no colour that is not a token" rule (plan F1, Task 2).
 *
 * `src/styles/component-tokens.test.ts` runs
 * `sourceTokenViolations` over every `.tsx` file
 * in `src/components/ui`; each component test runs
 * `renderedClassViolations` over the classes its component
 * actually renders. Both share the per-class check below,
 * so a class that passes one check passes the other.
 *
 * What is illegal in a UI component:
 *  - a hex colour (`#fff`) — a literal colour bypasses
 *    tokens.css and cannot follow the OS dark scheme;
 *  - an arbitrary colour value (`bg-[#fff]`, `text-[red]`,
 *    `border-[1px_#000]`) — same bypass, in utility form;
 *  - a shadcn semantic class (`bg-primary`,
 *    `text-primary-foreground`, …) — these resolve to
 *    shadcn's own variables, which this project never
 *    declares, or to a text colour used as a background;
 *  - a `ring-*` utility — the global `:focus-visible`
 *    outline in `globals.css` is the single focus
 *    treatment, so no component may carry its own ring.
 *
 * `bg-accent` is deliberately legal: it is the project's
 * solid accent token (`--color-accent`, `--accent-default`)
 * and the re-skin target for shadcn's `bg-primary` (see
 * the mapping table in the plan). The same holds for
 * `text-primary`, `text-secondary`, `text-muted` — the
 * project's text tokens — while their `*-foreground`
 * shadcn counterparts remain forbidden.
 */

/** shadcn semantic classes with no legal project
 *  meaning. `bg-accent` is deliberately absent: it
 *  is the project's solid accent token
 *  (`--color-accent`, `--accent-default`) and the
 *  re-skin target for shadcn's `bg-primary` (see
 *  the mapping table in the plan). The same holds
 *  for `text-primary`, `text-secondary`,
 *  `text-muted` — the project's text tokens —
 *  while their `*-foreground` shadcn counterparts
 *  remain forbidden. */
const FORBIDDEN_CLASSES = new Set([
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
]);

/** Tailwind's default colour palette. A utility
 *  that uses one of these names introduces a
 *  colour that is not a token and cannot follow
 *  the OS dark scheme. `transparent`, `current`
 *  and `inherit` are absent: they introduce no
 *  colour of their own. */
const DEFAULT_COLOUR =
  /^(?:black|white|slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)(?:-[0-9]{1,3})?$/;

/** Utilities that accept a colour and therefore must
 *  not carry an arbitrary value. */
const ARBITRARY_COLOUR =
  /^(?:[a-z-]+:)*(?:bg|text|border|ring|outline|fill|stroke|from|via|to)-\[/;

/** The colour utilities whose value may be a
 *  default-palette name. */
const COLOUR_UTILITIES =
  /^(?:bg|text|border|outline|fill|stroke|from|via|to)-/;

/** A class-like token in source: optional variant prefixes
 *  (`hover:`, `focus-visible:`, …), a utility name, an
 *  optional opacity modifier. */
const CLASS_TOKEN =
  /(?:[a-z-]+:)*[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?:\/[0-9]+)?/g;

/** Strip comments: a guard must not fail on its own
 *  documentation, which legitimately discusses the classes
 *  it forbids. */
function stripComments(source: string): string {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, " ")
    .replace(/\/\/.*$/gm, " ");
}

/** The base utility of a class: `hover:bg-primary/90` →
 *  `bg-primary`. Arbitrary values are handled before this
 *  runs, so a `:` inside `[...]` cannot confuse it. */
function baseUtility(className: string): string {
  return className.slice(className.lastIndexOf(":") + 1).replace(
    /\/[0-9]+$/,
    "",
  );
}

/** Violations carried by a single class. */
export function classViolations(className: string): string[] {
  const violations: string[] = [];

  if (ARBITRARY_COLOUR.test(className)) {
    violations.push(
      `arbitrary colour class "${className}" — use a token`,
    );
    return violations;
  }

  const base = baseUtility(className);
  if (base.startsWith("ring")) {
    violations.push(
      `ring utility "${className}" — focus visibility is the global :focus-visible outline`,
    );
  }
  if (base.startsWith("bg-gradient")) {
    violations.push(
      `gradient utility "${className}" — §37 allows no gradients`,
    );
  }
  if (FORBIDDEN_CLASSES.has(base)) {
    violations.push(
      `shadcn semantic class "${className}" — not a project token`,
    );
  }
  if (
    COLOUR_UTILITIES.test(base) &&
    DEFAULT_COLOUR.test(base.replace(COLOUR_UTILITIES, ""))
  ) {
    violations.push(
      `Tailwind default colour "${className}" — use a token`,
    );
  }
  return violations;
}

/** Violations in a rendered `className` string. */
export function renderedClassViolations(className: string): string[] {
  return className
    .split(/\s+/)
    .filter(Boolean)
    .flatMap((className) => classViolations(className));
}

/** Violations in a `.tsx` source file: hex colours, plus
 *  every class-like token run through `classViolations`. */
export function sourceTokenViolations(source: string): string[] {
  const code = stripComments(source);
  const violations: string[] = [];

  for (const match of code.matchAll(/#[0-9a-fA-F]{3,8}\b/g)) {
    violations.push(`hex colour "${match[0]}" — use a token`);
  }
  for (const match of code.matchAll(CLASS_TOKEN)) {
    for (const violation of classViolations(match[0])) {
      violations.push(violation);
    }
  }
  return violations;
}
