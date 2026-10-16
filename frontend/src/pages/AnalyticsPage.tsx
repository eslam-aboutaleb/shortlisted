import { PageHeader } from "@/components/layout/AppShell";
import { GroupedBarChart } from "@/components/ui/bar-chart";
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import { api, type MeasuredCount, type ResponseAnalytics } from "@/lib/api";
import { useQuery } from "@tanstack/react-query";

function formatRate(value: number | null): string {
  return value === null ? "Not measurable" : `${Math.round(value * 100)}%`;
}

/**
 * A disclosed range, or the half of it that was disclosed.
 *
 * A posting may state only a floor or only a ceiling, and half a range
 * is a real disclosure rather than a missing value. Rendering the
 * absent half as a hyphen leaves the reader with "50000 - -", which
 * reads as a rendering fault instead of as "the employer named a floor
 * and no ceiling" - the same confusion "Salary not stated" exists to
 * avoid one section up the page.
 *
 * The bounds arrive as decimal strings, not numbers: a binary float
 * cannot hold a currency amount, so `_money_mean`
 * (`backend/app/interfaces/api/routers/analytics.py:635`) returns a
 * quantized string and the amount is printed exactly as it was
 * measured - no `Intl.NumberFormat` grouping that would change
 * `90000` into `90,000` here while every other count on this page
 * stays ungrouped.
 */
function formatSalaryRange(
  min: string | null | undefined,
  max: string | null | undefined,
): string {
  // An absent key and an explicit null are the same disclosure: none.
  const floor = min ?? null;
  const ceiling = max ?? null;
  if (floor === null && ceiling === null) return "Not stated";
  if (floor === null) return `Up to ${ceiling}`;
  if (ceiling === null) return `From ${floor}`;
  return `${floor} - ${ceiling}`;
}

/**
 * The shortest unambiguous x-axis label for a weekly bucket.
 *
 * `_iso_week` (`backend/app/interfaces/api/routers/analytics.py:472`)
 * builds the label from `isocalendar()` as `YYYY-Wnn` - zero-padded,
 * so the field is always two digits and every label in a timeline is
 * the same width. The year is redundant on the axis: the bucket's
 * `week_start` sits in the table below and names it, and an axis that
 * spans a year boundary says so for itself when the week number
 * resets to W01 on the other side of it. So the axis carries the
 * trailing segment alone, and anything that is not that shape is
 * passed through untouched, because the frontend does not own the
 * backend's label format.
 */
function shortWeekLabel(week: string): string {
  const match = /^(\d{4})-W(\d{2})$/.exec(week);
  return match ? `W${match[2]}` : week;
}

function CountCard({ label, metric }: { label: string; metric: MeasuredCount }) {
  return (
    <li className="rounded-lg border border-border-subtle bg-raised p-5 shadow-sm">
      <p className="text-sm font-medium text-secondary">{label}</p>
      <p className="mt-2 text-3xl font-semibold tracking-tight">
        {metric.supported && metric.count !== null ? metric.count : "Not measurable"}
      </p>
      <p className="mt-2 text-xs text-muted-safe">
        {metric.supported
          ? `Statuses: ${metric.statuses.join(", ") || "none"}`
          : metric.note}
      </p>
    </li>
  );
}

function AnalyticsContent({ data }: { data: ResponseAnalytics }) {
  const { outcomes, rates, average_fit_score, average_salary, timeline } = data;
  return (
    <>
      <section aria-labelledby="outcome-counts-heading">
        <h2 id="outcome-counts-heading" className="mb-3 text-lg font-semibold">
          Application outcomes
        </h2>
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <CountCard label="Applications" metric={outcomes.applications} />
          <CountCard label="Responses" metric={outcomes.responses} />
          <CountCard label="Interviews" metric={outcomes.interviews} />
          <CountCard label="Rejections" metric={outcomes.rejections} />
          <CountCard label="Offers" metric={outcomes.offers} />
        </ul>
      </section>

      <section aria-labelledby="rates-heading" className="mt-8">
        <h2 id="rates-heading" className="mb-3 text-lg font-semibold">
          Rates and averages
        </h2>
        <div className="grid gap-4 md:grid-cols-2">
          <div className="rounded-lg border border-border-subtle bg-raised p-5 shadow-sm">
            <h3 className="font-medium">Rates</h3>
            <dl className="mt-3 space-y-2 text-sm">
              {rates.map((rate) => (
                <div key={rate.name} className="flex justify-between gap-4">
                  <dt className="text-secondary">{rate.name}</dt>
                  <dd>{formatRate(rate.value)}</dd>
                </div>
              ))}
            </dl>
          </div>
          <div className="rounded-lg border border-border-subtle bg-raised p-5 shadow-sm">
            <h3 className="font-medium">Fit score</h3>
            <p className="mt-3 text-3xl font-semibold tracking-tight">
              {average_fit_score.value === null
                ? "Not measurable"
                : average_fit_score.value.toFixed(1)}
            </p>
            <p className="mt-1 text-sm text-secondary">
              {average_fit_score.sample_size} scored posting
              {average_fit_score.sample_size === 1 ? "" : "s"}
            </p>
          </div>
        </div>
      </section>

      <section aria-labelledby="salary-heading" className="mt-8">
        <h2 id="salary-heading" className="mb-3 text-lg font-semibold">
          Average disclosed salary
        </h2>
        {average_salary.by_currency.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border p-6 text-sm text-secondary">
            No normalized salary data is available yet.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full text-sm">
              <caption className="sr-only">Average annual salary by currency</caption>
              <thead>
                <tr>
                  <th className="px-3 py-2 text-left">Currency</th>
                  <th className="px-3 py-2 text-left">Range</th>
                  <th className="px-3 py-2 text-left">Postings</th>
                </tr>
              </thead>
              <tbody>
                {average_salary.by_currency.map((salary) => (
                  <tr key={salary.currency} className="border-t border-border-subtle">
                    <th scope="row" className="px-3 py-2 text-left">
                      {salary.currency}
                    </th>
                    <td className="px-3 py-2">
                      {formatSalaryRange(
                        salary.average_min_annual,
                        salary.average_max_annual,
                      )}
                    </td>
                    <td className="px-3 py-2">{salary.postings}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="timeline-heading" className="mt-8">
        <h2 id="timeline-heading" className="mb-3 text-lg font-semibold">
          Weekly activity
        </h2>
        {timeline.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border p-6 text-sm text-secondary">
            No application activity yet.
          </p>
        ) : (
          <>
            <GroupedBarChart
              className="mb-4"
              describedById="weekly-figures"
              title="Applications and rejections per week"
              data={timeline.map((week) => ({
                label: shortWeekLabel(week.week),
                values: { applications: week.applications, rejections: week.rejections },
              }))}
              series={[
                {
                  key: "applications",
                  label: "Applications",
                  color: "var(--accent-default)",
                },
                { key: "rejections", label: "Rejections", color: "var(--status-danger)" },
              ]}
            />
            <div className="overflow-x-auto rounded-lg border border-border">
              <table id="weekly-figures" className="w-full text-sm">
                <caption className="sr-only">
                  The exact weekly figures behind the chart above: applications and
                  rejections per ISO week, with the rejection rate.
                </caption>
                <thead>
                  <tr>
                    <th className="px-3 py-2 text-left">Week</th>
                    <th className="px-3 py-2 text-left">Applications</th>
                    <th className="px-3 py-2 text-left">Rejections</th>
                    <th className="px-3 py-2 text-left">Rejection rate</th>
                  </tr>
                </thead>
                <tbody>
                  {timeline.map((week) => (
                    <tr key={week.week} className="border-t border-border-subtle">
                      <th scope="row" className="px-3 py-2 text-left">
                        {week.week}
                      </th>
                      <td className="px-3 py-2">{week.applications}</td>
                      <td className="px-3 py-2">{week.rejections}</td>
                      <td className="px-3 py-2">{formatRate(week.rejection_rate)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </>
  );
}

export function AnalyticsPage() {
  const analytics = useQuery({
    queryKey: ["analytics-responses"],
    queryFn: () => api.analyticsResponses(),
    staleTime: 30_000,
  });

  return (
    <>
      <PageHeader
        title="Analytics"
        description="Application outcomes, rates, salary, and weekly activity."
      />
      <ReadinessNotice />
      {analytics.isPending ? <LoadingState label="Loading analytics" /> : null}
      {analytics.error ? <ErrorState error={analytics.error} /> : null}
      {analytics.data ? <AnalyticsContent data={analytics.data} /> : null}
    </>
  );
}
