# Visual baselines

Screenshots are separated by Playwright's `{platform}` token. The application uses system fonts: macOS and Ubuntu have different glyph metrics and line wrapping. Comparison tolerances are unchanged.

- `darwin/`: original reviewed macOS baselines, moved without byte changes.
- `linux/`: reviewed Ubuntu 24.04 Chromium captures from CI run 40700939206, artifact 12823312170, head `2da553f4e99bf016605ea94160c111656e778f9c`. Each of the 33 captures is byte-identical across the original attempt and retry. The normal comparison artifacts were inspected and promoted locally after identifying the platform mismatch; no CI snapshot-update command was used.

The browser job is pinned to Ubuntu 24.04. Readiness assertions, the deliberate style-drift negative test, the prohibition on CI `--update-snapshots`, and the immutable-baselines check remain enabled. These images compare layouts; separate functional journeys certify actions. Existing scaffold/error states are not evidence of a working feature.

To regenerate intentionally on the target platform:

```sh
pnpm exec playwright test e2e/visual.spec.ts -g 'visual baselines' --update-snapshots
```

Review the image differences, then run the suite in comparison mode, including the deliberate-drift case. Never update snapshots in CI.

P1 page updates: the nine Linux job list/detail and application-list captures were reviewed at all three widths from run 40739051261, artifact 12840685848, source head `5ed2a0356b879b9f09455800866fd14bfcac8838`. Original and retry captures are byte-identical. These match the intentional P1 currency/cadence filters, direct application association, receipt-based submission date and attention ordering already represented by the macOS images. All 135 functional tests and the production isolation suite passed in that run. The nine images were promoted locally; CI still only compares committed baselines.

Attention-control update: all 33 Linux captures were reviewed from run 40740324985, artifact 12841475075, source head `650e3654134a7f63c01206b2f8ee81211deabcd6`. Each is byte-identical on retry. Pixel comparisons against the reviewed P1 images confirm that every changed pixel is within the top 56-pixel header, reflecting removal of the unsupported Agent Idle claim. Job/application content is unchanged. Representative desktop/mobile images were inspected; all captures were promoted locally with no CI snapshot updating or tolerance changes.

UI updates the baselines predated: 23 of the 33 Linux captures were promoted
from CI run 46528010812, artifact 15432298064, head
`f706fb367b19c1ff3110292b84387bf5c63ab30b`. Three changes explain every differing
pixel, and each was checked against the images before promotion:

- The sidebar gained Activity and Decisions under Track progress (`NAV_GROUPS` in
  `AppShell.tsx`), so every page's sidebar is two rows taller. The nav list is the
  sidebar's `overflow-y-auto` region and the Setup entry sits outside it, so the
  last Preferences entry (Connections) is below the fold at 900px height and is
  reached by scrolling that region, as before.
- Settings gained the "Job sources and agent access" section: the free job feeds
  and the connected-agent scopes, each with a switch. It sits above Instant stop,
  which is why the settings captures differ over their whole height.
- The jobs card gained an "Exclude <company> from searches" action, which reflows
  that card's controls onto a second row.

Pages whose only difference is the sidebar are the remaining twenty. The attempt
and its retry reported the same pixel counts for every snapshot; the Playwright
report keeps only the final attempt, so byte-identity across the two was not
re-checked from this artifact. No CI snapshot-update command was used and
comparison tolerances are unchanged.
