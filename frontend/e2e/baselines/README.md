# Visual baselines

Screenshots are separated by Playwright's `{platform}` token. The application uses system fonts: macOS and Ubuntu have different glyph metrics and line wrapping. Comparison tolerances are unchanged.

- `darwin/`: original reviewed macOS baselines, moved without byte changes.
- `linux/`: reviewed Ubuntu 24.04 Chromium captures from [CI run 40700939206](https://github.com/eslam-aboutaleb/job-hunting-assistant/actions/runs/40700939206), artifact 12823312170, head `2da553f4e99bf016605ea94160c111656e778f9c`. Each of the 33 captures is byte-identical across the original attempt and retry. The normal comparison artifacts were inspected and promoted locally after identifying the platform mismatch; no CI snapshot-update command was used.

The browser job is pinned to Ubuntu 24.04. Readiness assertions, the deliberate style-drift negative test, the prohibition on CI `--update-snapshots`, and the immutable-baselines check remain enabled. These images compare layouts; separate functional journeys certify actions. Existing scaffold/error states are not evidence of a working feature.

To regenerate intentionally on the target platform:

```sh
pnpm exec playwright test e2e/visual.spec.ts -g 'visual baselines' --update-snapshots
```

Review the image differences, then run the suite in comparison mode, including the deliberate-drift case. Never update snapshots in CI.
