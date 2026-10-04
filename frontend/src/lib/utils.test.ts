/**
 * `cn` — the class combiner every UI component uses.
 *
 * `clsx` merges conditional classes; `tailwind-merge` dedupes
 * conflicting utilities so the last one wins (`px-2 px-4` →
 * `px-4`). Without the merge, a component default and a caller's
 * override would both apply, and the winner would be decided by
 * CSS source order instead of class order.
 */

import { describe, expect, it } from "vitest";

import { cn } from "./utils";

describe("cn", () => {
  it("joins classes with spaces", () => {
    expect(cn("px-2", "py-1")).toBe("px-2 py-1");
  });

  it("merges conditional classes", () => {
    // Falsy conditions contribute nothing, like
    // clsx. The conditions are variables, not
    // literals, so the merge is actually exercised.
    const isHidden: boolean | undefined = false;
    const note: string | undefined = undefined;
    expect(
      cn("base", isHidden && "hidden", note && "nope", "extra"),
    ).toBe("base extra");
  });

  it("dedupes conflicting utilities, last one wins", () => {
    expect(cn("px-2", "px-4")).toBe("px-4");
  });

  it("keeps non-conflicting utilities", () => {
    expect(cn("px-2", "py-4")).toBe("px-2 py-4");
  });

  it("handles objects and arrays like clsx", () => {
    expect(cn("a", { b: true, c: false }, ["d", "e"])).toBe("a b d e");
  });

  it("dedupes token classes that share a utility group", () => {
    // A caller overriding a component's surface must win, and the
    // losing token must not linger in the class list.
    expect(cn("bg-raised", "bg-canvas")).toBe("bg-canvas");
    expect(cn("text-secondary", "text-primary")).toBe("text-primary");
  });

  it("returns an empty string for no input", () => {
    expect(cn()).toBe("");
  });
});
