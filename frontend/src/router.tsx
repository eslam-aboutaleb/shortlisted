/**
 * Route tree and the seven placeholder pages.
 *
 * Every route renders real loading, empty and error states from the start, so
 * the shell is never a blank screen. The pages call the API and translate an
 * `ApiProblem` into a message that names the reason - a blocked action says
 * which rule refused it, not "something went wrong".
 */

import {
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  redirect,
} from "@tanstack/react-router";

import { AppShell, PageHeader } from "@/components/layout/AppShell";
import { OnboardingPage } from "@/features/onboarding/OnboardingPage";
import { api, ApiProblem, type ReadinessResponse } from "@/lib/api";
import { useReadiness } from "@/lib/queries";

/* -------------------------------------------------------------------------- */
/* shared states                                                             */
/* -------------------------------------------------------------------------- */

export function LoadingState({ label = "Loading" }: { label?: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-lg border border-border-subtle p-6"
    >
      <span className="text-sm text-secondary">{label}&hellip;</span>
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="rounded-lg border border-dashed border-border p-8 text-center">
      <h2 className="text-lg font-semibold">{title}</h2>
      <p className="mx-auto mt-2 max-w-prose text-sm text-secondary">{description}</p>
      {action ? <div className="mt-4 flex justify-center">{action}</div> : null}
    </div>
  );
}

export function ErrorState({ error }: { error: unknown }) {
  // Every failure the API produces is an ApiProblem with a `code`, so the UI
  // can be specific instead of guessing.
  if (error instanceof ApiProblem) {
    const heading = error.isBlocked
      ? "Blocked by policy"
      : error.needsUserAction
        ? "Waiting for you"
        : error.isNotImplemented
          ? "Not available yet"
          : "Something went wrong";
    return (
      <div
        role="alert"
        className="rounded-lg border border-status-danger bg-status-danger-surface p-6"
      >
        <h2 className="text-base font-semibold">{heading}</h2>
        <p className="mt-1 text-sm text-secondary">{error.message}</p>
        {error.rule ? (
          <p className="mt-2 text-xs text-muted-safe">
            Rule: <code>{error.rule}</code>
          </p>
        ) : null}
        {error.prompt ? <p className="mt-2 text-sm">{error.prompt}</p> : null}
        {error.traceId ? (
          <p className="mt-2 text-xs text-muted-safe">
            Trace: <code>{error.traceId}</code>
          </p>
        ) : null}
      </div>
    );
  }
  return (
    <div role="alert" className="rounded-lg border border-status-danger p-6">
      <h2 className="text-base font-semibold">Something went wrong</h2>
      <p className="mt-1 text-sm text-secondary">
        {error instanceof Error ? error.message : "An unexpected error occurred."}
      </p>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* pages                                                                     */
/* -------------------------------------------------------------------------- */

interface PageProps {
  title: string;
  description: string;
  emptyTitle: string;
  emptyDescription: string;
  useQuery: () => {
    data: ReadinessResponse | undefined;
    isPending: boolean;
    error: unknown;
  };
}

function PlaceholderPage({
  title,
  description,
  emptyTitle,
  emptyDescription,
  useQuery,
}: PageProps) {
  const { data, isPending, error } = useQuery();
  const anyUnhealthy = data?.dependencies.some((d) => !d.healthy) ?? false;

  return (
    <>
      <PageHeader title={title} description={description} />
      {isPending ? <LoadingState label={`Loading ${title.toLowerCase()}`} /> : null}
      {error ? <ErrorState error={error} /> : null}
      {!isPending && !error && anyUnhealthy ? (
        <div
          role="status"
          className="mb-4 rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
        >
          A service is unavailable:{" "}
          {data?.dependencies
            .filter((d) => !d.healthy)
            .map((d) => d.name)
            .join(", ")}
          . Start it with <code>make up</code>.
        </div>
      ) : null}
      {!isPending && !error ? (
        <EmptyState title={emptyTitle} description={emptyDescription} />
      ) : null}
    </>
  );
}

function DashboardPage() {
  return (
    <PlaceholderPage
      title="Dashboard"
      description="Discovery funnel, applications in flight, and anything waiting on you."
      emptyTitle="No runs yet"
      emptyDescription="Start a discovery run and the funnel, your shortlist, and every paused application will appear here."
      useQuery={useReadiness}
    />
  );
}

function JobsPage() {
  return (
    <PlaceholderPage
      title="Jobs"
      description="Discovered jobs, their fit analysis, and your shortlist."
      emptyTitle="No jobs discovered"
      emptyDescription="Configure your search matrix on the Settings page, then run discovery. Salary-unknown postings are kept and labelled, never hidden."
      useQuery={useReadiness}
    />
  );
}

function ApplicationsPage() {
  return (
    <PlaceholderPage
      title="Applications"
      description="Every application, its status, and the answers awaiting your review."
      emptyTitle="No applications"
      emptyDescription="Applications are prepared to READY_FOR_REVIEW first. Nothing is ever submitted without you clicking Submit."
      useQuery={useReadiness}
    />
  );
}

function ProfilePage() {
  return (
    <PlaceholderPage
      title="Profile"
      description="The extracted profile and the career facts behind it."
      emptyTitle="No profile yet"
      emptyDescription="Upload your CV to extract a profile. Every extracted fact keeps a link to the passage it came from."
      useQuery={useReadiness}
    />
  );
}

function ResumesPage() {
  return (
    <PlaceholderPage
      title="Resumes"
      description="Your original CV and the tailored versions generated per application."
      emptyTitle="No resumes"
      emptyDescription="Your original upload is immutable. Tailored versions reorder and emphasise existing facts; they never introduce new claims."
      useQuery={useReadiness}
    />
  );
}

function AnswerBankPage() {
  return (
    <PlaceholderPage
      title="Answer Bank"
      description="Reusable answers to the questions ATS forms keep asking."
      emptyTitle="No saved answers"
      emptyDescription="Answers you confirm once can be reused. EEO answers default to “prefer not to answer” and are never inferred."
      useQuery={useReadiness}
    />
  );
}

function SettingsPage() {
  return (
    <PlaceholderPage
      title="Settings"
      description="Search preferences, salary floors, exclusions, and per-source compliance decisions."
      emptyTitle="Nothing configured"
      emptyDescription="Set your role families, locations, excluded companies, and EGP/USD salary floors. The default mode is PREPARE_ONLY."
      useQuery={useReadiness}
    />
  );
}

/* -------------------------------------------------------------------------- */
/* router                                                                    */
/* -------------------------------------------------------------------------- */

const rootRoute = createRootRoute({
  component: () => (
    <div>
      <Outlet />
    </div>
  ),
});

const shellRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: "shell",
  component: AppShell,
});

/** `/onboarding` with no step redirects to the first step. */
const onboardingIndexRoute = createRoute({
  getParentRoute: () => shellRoute,
  path: "onboarding",
  beforeLoad: () => {
    // TanStack Router signals a redirect by throwing a
    // Response object, which the router catches; it is
    // not an Error, so the lint rule does not apply.
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({ to: "/onboarding/1" });
  },
  component: () => null,
});

function child(path: string, component: () => React.JSX.Element) {
  return createRoute({
    getParentRoute: () => shellRoute,
    path,
    component,
  });
}

const indexRoute = createRoute({
  getParentRoute: () => shellRoute,
  path: "/",
  component: DashboardPage,
});

export const routeTree = rootRoute.addChildren([
  shellRoute.addChildren([
    indexRoute,
    onboardingIndexRoute,
    child("jobs", JobsPage),
    child("applications", ApplicationsPage),
    child("profile", ProfilePage),
    child("resumes", ResumesPage),
    child("answer-bank", AnswerBankPage),
    child("settings", SettingsPage),
    child("onboarding/$step", OnboardingPage),
  ]),
]);

/** Every navigable path, as a closed union. */
export const APP_ROUTE_PATHS = [
  "/",
  "/jobs",
  "/applications",
  "/profile",
  "/resumes",
  "/answer-bank",
  "/settings",
  "/onboarding",
] as const;

export type AppRoutePath = (typeof APP_ROUTE_PATHS)[number];

export function createAppRouter() {
  return createRouter({
    routeTree,
    defaultPreload: "intent",
    defaultPendingComponent: () => <LoadingState />,
    defaultErrorComponent: ({ error }: { error: unknown }) => (
      <ErrorState error={error} />
    ),
  });
}

// NOTE: no global `Register` augmentation.
//
// `Register` lives in `@tanstack/router-core` and is only re-exported by
// `@tanstack/react-router`; declaration merging does not apply to a re-export
// alias. Augmenting router-core directly is circular (Register -> router ->
// Register) and resolves to an untyped fallback, leaving `Link` with
// `"/" | "." | ".."`. Route safety is therefore enforced by `APP_ROUTE_PATHS`
// plus `satisfies` at each navigation definition, which fails the build if a
// nav entry ever names a route that does not exist.

export { api };
