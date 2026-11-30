import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";

import * as icons from "./icons";

const ICONS = Object.entries(icons).filter(
  (
    entry,
  ): entry is [string, (props: React.SVGProps<SVGSVGElement>) => React.ReactElement] =>
    typeof entry[1] === "function",
);

describe("icons", () => {
  it("exports the full icon set", () => {
    expect(ICONS.length).toBeGreaterThanOrEqual(30);
  });

  it.each(ICONS)("%s draws an svg with at least one shape", (_name, Icon) => {
    const { container } = render(<Icon />);
    const svg = container.querySelector("svg");
    expect(svg).not.toBeNull();
    expect(
      svg!.querySelector("path, circle, rect, line, polyline, polygon"),
    ).not.toBeNull();
  });

  it.each(ICONS)("%s is decorative unless the caller labels it", (_name, Icon) => {
    const { container } = render(<Icon />);
    expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });

  it.each(ICONS)("%s passes size and class through to the svg", (_name, Icon) => {
    const { container } = render(<Icon className="size-7" data-testid="icon" />);
    const svg = container.querySelector("svg")!;
    expect(svg).toHaveClass("size-7");
    expect(svg).toHaveAttribute("data-testid", "icon");
  });
});
