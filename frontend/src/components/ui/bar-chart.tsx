/**
 * A grouped bar chart, hand-rolled in inline SVG.
 *
 * There is no charting dependency in this project, by design: the
 * bundle budget is 200 KB gzipped and §37 forbids a dependency for
 * a job-search tool's one time series. Everything below is a few
 * `<rect>` elements and arithmetic in a fixed `viewBox`.
 *
 * ## Known limitation, stated rather than hidden
 *
 * A fixed `viewBox` scales the whole chart proportionally, so it
 * cannot give legible axis type at both 375 px and 1440 px. At
 * 834 px the chart renders about 700 px wide (scale ~1.09) and a
 * 9-unit label is about 10 px, which is fine. At 375 px the chart
 * renders about 343 px (scale ~0.54) and those labels are about
 * 5 px, which is not readable.
 *
 * That is accepted because the chart's job is the *shape* of the
 * trend - a rising rejection rate is visible before it is legible -
 * and the exact figures sit in the table the chart is placed above,
 * which is readable at every width. Considered and rejected: a
 * `ResizeObserver` swapping the `viewBox` per breakpoint (real
 * complexity, and it makes the chart untestable as a pure function
 * of its data), and a horizontally scrollable chart (it would break
 * the no-overflow assertion the responsive suite makes at 375 px).
 *
 * ## Colour
 *
 * Every colour here is a design token reference passed as an SVG
 * attribute - `fill="var(--status-danger)"`. The component-token
 * guard scans this file and fails on a hex or an arbitrary
 * `fill-[...]` utility, because a literal colour bypasses
 * `tokens.css` and cannot follow the OS dark scheme.
 */

import { cn } from "@/lib/utils";

export interface ChartSeries {
  readonly key: string;
  readonly label: string;
  /** A CSS colour. Expected to be a design token: `var(--accent-default)`. */
  readonly color: string;
}

export interface ChartDatum {
  readonly label: string;
  readonly values: Readonly<Record<string, number>>;
}

/** viewBox geometry. Every number below is in these units. */
const VIEW_WIDTH = 640;
const VIEW_HEIGHT = 240;
const PADDING_TOP = 12;
const PADDING_RIGHT = 8;
const PADDING_BOTTOM = 26;
const PADDING_LEFT = 30;

const PLOT_WIDTH = VIEW_WIDTH - PADDING_LEFT - PADDING_RIGHT;
const PLOT_HEIGHT = VIEW_HEIGHT - PADDING_TOP - PADDING_BOTTOM;

/** How many x-axis labels may be drawn before they collide. */
const MAX_X_LABELS = 6;

/**
 * The y-axis ceiling: the smallest 1/2/5×10^n at or above the largest
 * value. Derived from the data rather than fixed, because the suite
 * that guards this chart (`e2e/responsive.spec.ts`) does not mock the API -
 * it runs against the real backend, so the timeline may hold any number
 * of weeks with any magnitudes. A ceiling of "10" would clip a real
 * month; a ceiling of "10 million" would flatten a quiet one.
 */
export function niceMax(values: readonly number[]): number {
  const largest = Math.max(0, ...values);
  if (largest === 0) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(largest));
  for (const step of [1, 2, 5, 10]) {
    const candidate = step * magnitude;
    if (candidate >= largest) return candidate;
  }
  return 10 * magnitude;
}

/**
 * Every Nth datum gets an x-axis label, so `MAX_X_LABELS` labels fit at
 * any width. A 52-week timeline against a 343px mobile viewport cannot
 * label every week, and trying produces overlapping text that is worse
 * than no text.
 */
export function labelStride(count: number): number {
  return Math.max(1, Math.ceil(count / MAX_X_LABELS));
}

export function GroupedBarChart({
  data,
  series,
  title,
  describedById,
  className,
}: {
  readonly data: readonly ChartDatum[];
  readonly series: readonly ChartSeries[];
  readonly title: string;
  /**
   * The id of the companion table, when one exists: the element that
   * holds the chart's exact figures. Referenced with
   * `aria-describedby`, so a screen reader hears the figures with the
   * shape instead of a chart it can only be told the title of.
   */
  readonly describedById?: string;
  readonly className?: string;
}): React.ReactElement | null {
  if (data.length === 0) return null;

  const max = niceMax(
    data.flatMap((datum) => series.map((entry) => datum.values[entry.key] ?? 0)),
  );
  const groupWidth = PLOT_WIDTH / data.length;
  const innerGap = 3;
  // A long timeline squeezes groups toward zero width. One viewBox unit
  // is the floor: below it a bar is a hairline, and a hairline is noise.
  const barWidth = Math.max(
    1,
    (groupWidth - innerGap * (series.length + 1)) / series.length,
  );
  const stride = labelStride(data.length);
  const gridValues = [0, max / 2, max];

  return (
    <figure className={cn("m-0", className)}>
      <svg
        viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
        className="h-auto w-full"
        role="img"
        aria-label={title}
        aria-describedby={describedById}
      >
        <title>{title}</title>

        {gridValues.map((value) => {
          const y = PADDING_TOP + PLOT_HEIGHT - (value / max) * PLOT_HEIGHT;
          return (
            <g key={value}>
              <line
                x1={PADDING_LEFT}
                x2={VIEW_WIDTH - PADDING_RIGHT}
                y1={y}
                y2={y}
                stroke="var(--border-subtle)"
                strokeWidth={1}
              />
              <text
                x={PADDING_LEFT - 6}
                y={y + 3}
                fontSize={9}
                textAnchor="end"
                fill="var(--text-muted-safe)"
              >
                {value}
              </text>
            </g>
          );
        })}

        {data.map((datum, groupIndex) => {
          const groupX = PADDING_LEFT + groupIndex * groupWidth;
          return (
            <g key={datum.label}>
              {series.map((entry, seriesIndex) => {
                const value = datum.values[entry.key] ?? 0;
                const height = (value / max) * PLOT_HEIGHT;
                return (
                  <rect
                    key={entry.key}
                    x={groupX + innerGap + seriesIndex * (barWidth + innerGap)}
                    y={PADDING_TOP + PLOT_HEIGHT - height}
                    width={barWidth}
                    height={height}
                    fill={entry.color}
                    rx={1}
                  />
                );
              })}
              {groupIndex % stride === 0 ? (
                <text
                  x={groupX + groupWidth / 2}
                  y={VIEW_HEIGHT - PADDING_BOTTOM + 12}
                  fontSize={9}
                  textAnchor="middle"
                  fill="var(--text-secondary)"
                >
                  {datum.label}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>

      <figcaption className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-secondary">
        {series.map((entry) => (
          <span key={entry.key} className="inline-flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className="size-2 rounded-sm"
              style={{ backgroundColor: entry.color }}
            />
            {entry.label}
          </span>
        ))}
      </figcaption>
    </figure>
  );
}
