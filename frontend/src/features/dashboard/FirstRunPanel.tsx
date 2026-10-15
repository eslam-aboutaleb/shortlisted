/**
 * The first-run panel, and the one-line version of it an empty state can
 * carry.
 *
 * Onboarding is the product's first run, and until plan 41 it was a route
 * a new candidate had to be told about. This panel is the tell: it names
 * what setup still asks for and links into the wizard at the step that
 * answers it. Two rules keep it from becoming a wall:
 *
 *  - **It is an offer, not a gate.** It sits above the search box, never
 *    in front of it. A candidate who wants to search now searches now, and
 *    the panel says so.
 *  - **It disappears when setup is done.** The state comes from
 *    `setup-status`, which reads the profile and the preferences the
 *    backend already holds, so there is nothing to clear by hand.
 */

import { Link } from "@tanstack/react-router";

import { CV_STEP, useSetupStatus } from "./setup-status";

/**
 * The panel above the search box, naming what setup still asks for.
 *
 * Renders nothing until the read has answered that setup is unfinished:
 * a read still in flight, or one that failed, is not a claim that
 * anything is missing.
 */
export function FirstRunPanel() {
  const setup = useSetupStatus();
  const status = setup.data;
  if (status?.state !== "incomplete") return null;

  // The panel's own action is the wizard's entry: step 1 is where setup
  // starts, and the steps named above are the shortcuts past the ones
  // this candidate has already answered.
  const entryStep = CV_STEP.step;

  return (
    <section
      aria-labelledby="first-run-heading"
      className="mb-6 rounded-2xl border border-accent bg-accent-subtle p-5 shadow-sm sm:p-6"
    >
      <p className="text-xs font-semibold uppercase tracking-wide text-accent">
        Get started
      </p>
      <h2 id="first-run-heading" className="mt-2 text-lg font-semibold">
        Finish setting up your search
      </h2>
      <p className="mt-2 text-sm leading-6 text-secondary">
        {status.remaining.length === 1
          ? "One step is left before discovery can rank jobs against you."
          : "A few steps are left before discovery can rank jobs against you."}
      </p>

      <ol className="mt-3 flex flex-col gap-1 text-sm">
        {status.remaining.map((step) => (
          <li key={step.step}>
            <Link
              to={`/onboarding/${step.step}`}
              className="font-medium text-primary underline-offset-4 hover:underline"
            >
              Step {step.step}: {step.label}
            </Link>
          </li>
        ))}
      </ol>

      <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2">
        <Link
          to={`/onboarding/${entryStep}`}
          className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
        >
          Start with step {entryStep}
        </Link>
        {/* The offer is not a gate, and saying so is what stops the panel
            reading as one. */}
        <p className="text-xs text-muted-safe">
          Searching works before setup is finished: discovery uses whatever your
          preferences hold today.
        </p>
      </div>
    </section>
  );
}

/**
 * The same entry point, at the size an empty state can carry.
 *
 * An empty list is where a candidate who has not finished setup is most
 * likely to be looking, and "no recommendations yet" is a truer sentence
 * when it also says why. Renders nothing once setup is done, so a
 * candidate with a configured search never sees it.
 */
export function SetupHint() {
  const setup = useSetupStatus();
  const status = setup.data;
  if (status?.state !== "incomplete") return null;

  // The wizard's entry, the same destination the panel's own action uses:
  // an empty state offers the start of setup, and the panel above names
  // which steps are still unanswered.
  return (
    <div className="mt-2 text-sm">
      <Link
        to="/onboarding/1"
        className="font-medium text-primary underline-offset-4 hover:underline"
      >
        Finish setting up
      </Link>
      <span className="text-secondary">
        {" "}
        &mdash; {status.remaining.map((step) => step.label.toLowerCase()).join(", ")}{" "}
        {status.remaining.length === 1 ? "is" : "are"} next.
      </span>
    </div>
  );
}
