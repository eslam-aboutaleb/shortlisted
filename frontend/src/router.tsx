/**
 * Route tree.
 *
 * Every route renders real loading, empty and error states from
 * the start, so the shell is never a blank screen. The pages
 * call the API and translate an `ApiProblem` into a message that
 * names the reason - a blocked action says which rule refused
 * it, not "something went wrong".
 *
 * Page components are route-level code-split: each one is a
 * separate chunk loaded through `React.lazy`, so the initial
 * bundle carries only the shell and the router. The shared page
 * states live in `components/layout/PageStates.tsx` and are
 * re-exported here for existing importers.
 */

import { Suspense, lazy, type ComponentType } from "react";
import {
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  redirect,
} from "@tanstack/react-router";

import { AppShell } from "@/components/layout/AppShell";
import {
  ErrorState,
  LoadingState,
} from "@/components/layout/PageStates";
import { api } from "@/lib/api";

// Re-exported: `ErrorState` is part of this module's public
// surface (tests and the router's error component use it).
export {
  EmptyState,
  ErrorState,
  LoadingState,
} from "@/components/layout/PageStates";

/* -------------------------------------------------------------------------- */
/* lazy pages                                                                 */
/* -------------------------------------------------------------------------- */

/**
 * Wraps a lazily imported page in a `Suspense` boundary so the
 * chunk load shows the shared loading state instead of nothing.
 */
function lazyPage(load: () => Promise<{ default: ComponentType }>) {
  const Page = lazy(load);
  return function LazyPage() {
    return (
      <Suspense fallback={<LoadingState />}>
        <Page />
      </Suspense>
    );
  };
}

const DashboardPage = lazyPage(() =>
  import("@/pages/DashboardPage").then((m) => ({ default: m.DashboardPage })),
);
const JobsPage = lazyPage(() =>
  import("@/pages/JobsPage").then((m) => ({ default: m.JobsPage })),
);
const JobDetailsPage = lazyPage(() =>
  import("@/pages/JobDetailsPage").then((m) => ({
    default: m.JobDetailsPage,
  })),
);
const ApplicationsPage = lazyPage(() =>
  import("@/pages/ApplicationsPage").then((m) => ({
    default: m.ApplicationsPage,
  })),
);
const ApplicationReviewPage = lazyPage(() =>
  import("@/pages/ApplicationReviewPage").then((m) => ({
    default: m.ApplicationReviewPage,
  })),
);
const ApplicationBrowserPage = lazyPage(() =>
  import("@/pages/ApplicationBrowserPage").then((m) => ({
    default: m.ApplicationBrowserPage,
  })),
);
const ProfilePage = lazyPage(() =>
  import("@/pages/ProfilePage").then((m) => ({ default: m.ProfilePage })),
);
const ResumesPage = lazyPage(() =>
  import("@/pages/ResumesPage").then((m) => ({ default: m.ResumesPage })),
);
const AnswerBankPage = lazyPage(() =>
  import("@/pages/AnswerBankPage").then((m) => ({
    default: m.AnswerBankPage,
  })),
);
const SettingsPage = lazyPage(() =>
  import("@/pages/SettingsPage").then((m) => ({ default: m.SettingsPage })),
);
const AnalyticsPage = lazyPage(() =>
  import("@/pages/AnalyticsPage").then((m) => ({ default: m.AnalyticsPage })),
);
const OnboardingPage = lazyPage(() =>
  import("@/features/onboarding/OnboardingPage").then((m) => ({
    default: m.OnboardingPage,
  })),
);

/* -------------------------------------------------------------------------- */
/* router                                                                     */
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
    child("jobs/$id", JobDetailsPage),
    child("applications", ApplicationsPage),
    child("applications/$id/review", ApplicationReviewPage),
    child("applications/$id/browser", ApplicationBrowserPage),
    child("profile", ProfilePage),
    child("resumes", ResumesPage),
    child("answer-bank", AnswerBankPage),
    child("settings", SettingsPage),
    child("analytics", AnalyticsPage),
    child("onboarding/$step", OnboardingPage),
  ]),
]);

/** Every navigable path, as a closed union. */
export const APP_ROUTE_PATHS = [
  "/",
  "/jobs",
  "/jobs/$id",
  "/applications",
  "/applications/$id/review",
  "/applications/$id/browser",
  "/profile",
  "/resumes",
  "/answer-bank",
  "/settings",
  "/analytics",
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
