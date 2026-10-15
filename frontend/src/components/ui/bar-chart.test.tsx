/**
 * The grouped bar chart (plan 02).
 *
 * The component itself is arithmetic, so the tests that carry the
 * most weight are the two pure helpers: `niceMax` and `labelStride`
 * are what keep the chart honest when the timeline is not the six
 * tidy weeks this fixture has. The render tests then pin the parts
 * that would fail the token guard or the responsive suite: one bar
 * per datum per series, no distorted scaling, a legend, and null
 * for empty data.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { GroupedBarChart, labelStride, niceMax } from "./bar-chart";
import { renderedClassViolations } from "./token-classes";

const SERIES = [
  { key: "applications", label: "Applications", color: "var(--accent-default)" },
  { key: "rejections", label: "Rejections", color: "var(--status-danger)" },
] as const;

const DATA = [
  { label: "W36", values: { applications: 3, rejections: 1 } },
  { label: "W37", values: { applications: 5, rejections: 2 } },
  { label: "W38", values: { applications: 4, rejections: 1 } },
];

describe("niceMax", () => {
  it("is 1 for an all-zero timeline, rather than dividing by zero", () => {
    expect(niceMax([0, 0, 0])).toBe(1);
  });

  it("is 1 for empty input", () => {
    expect(niceMax([])).toBe(1);
  });

  it("rounds the ceiling up to the next 1/2/5 step", () => {
    expect(niceMax([3, 7, 4])).toBe(10);
    expect(niceMax([45, 120])).toBe(200);
  });

  it("is the value itself when the value is already a step", () => {
    expect(niceMax([20])).toBe(20);
  });
});

describe("labelStride", () => {
  it("labels every week when they fit", () => {
    expect(labelStride(6)).toBe(1);
  });

  it("thins a full year to at most six labels", () => {
    expect(labelStride(52)).toBe(9);
  });

  it("never strides below 1", () => {
    expect(labelStride(0)).toBe(1);
  });
});

describe("GroupedBarChart", () => {
  it("draws one rect per datum per series", () => {
    const { container } = render(
      <GroupedBarChart
        data={DATA}
        series={SERIES}
        title="Applications and rejections per week"
      />,
    );
    expect(container.querySelectorAll("rect")).toHaveLength(DATA.length * SERIES.length);
  });

  it("exposes the title as the image's accessible name", () => {
    render(
      <GroupedBarChart
        data={DATA}
        series={SERIES}
        title="Applications and rejections per week"
      />,
    );
    expect(
      screen.getByRole("img", { name: "Applications and rejections per week" }),
    ).toBeInTheDocument();
  });

  it("scales proportionally and never distorts a bar", () => {
    const { container } = render(
      <GroupedBarChart data={DATA} series={SERIES} title="Weekly" />,
    );
    const svg = container.querySelector("svg");
    expect(svg?.getAttribute("viewBox")).toBe("0 0 640 240");
    // The default preserveAspectRatio: a bar's length is the data, so a
    // stretch to `none` would be a lie about the numbers.
    expect(svg?.getAttribute("preserveAspectRatio")).toBeNull();
    expect(svg?.getAttribute("class")).toContain("w-full");
    expect(svg?.getAttribute("class")).toContain("h-auto");
  });

  it("names every series in the legend", () => {
    render(<GroupedBarChart data={DATA} series={SERIES} title="Weekly" />);
    expect(screen.getByText("Applications")).toBeInTheDocument();
    expect(screen.getByText("Rejections")).toBeInTheDocument();
  });

  it("labels every week while they fit, then thins", () => {
    const long = Array.from({ length: 8 }, (_, index) => ({
      label: `W${index + 1}`,
      values: { applications: index, rejections: 0 },
    }));
    const { container } = render(
      <GroupedBarChart data={long} series={SERIES} title="Weekly" />,
    );
    // labelStride(8) is 2, so weeks 1, 3, 5 and 7 carry a label.
    const labels = Array.from(container.querySelectorAll("text")).map(
      (node) => node.textContent,
    );
    expect(labels.filter((label) => /^W\d+$/.test(label ?? ""))).toEqual([
      "W1",
      "W3",
      "W5",
      "W7",
    ]);
  });

  it("carries no animation, so prefers-reduced-motion is satisfied trivially", () => {
    const { container } = render(
      <GroupedBarChart data={DATA} series={SERIES} title="Weekly" />,
    );
    expect(container.querySelector("animate")).toBeNull();
    expect(container.querySelector("animateTransform")).toBeNull();
    expect(container.querySelector("style")).toBeNull();
  });

  it("applies the caller's className", () => {
    const { container } = render(
      <GroupedBarChart data={DATA} series={SERIES} title="Weekly" className="mb-4" />,
    );
    expect((container.firstElementChild as HTMLElement).className).toContain("mb-4");
  });

  it("uses token classes only", () => {
    const { container } = render(
      <GroupedBarChart data={DATA} series={SERIES} title="Weekly" className="mb-4" />,
    );
    const figure = container.firstElementChild;
    expect(figure).not.toBeNull();
    expect(renderedClassViolations((figure as HTMLElement).className)).toEqual([]);
  });

  it("renders nothing for empty data", () => {
    const { container } = render(
      <GroupedBarChart data={[]} series={SERIES} title="Weekly" />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
