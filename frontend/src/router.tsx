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
 * states live in `components/ui/page-states.tsx` and are
 * re-exported here for existing importers.
 *
 * `/login` sits outside the shell, and the shell guards itself:
 * when the deployment requires a credential - and this browser has
 * none - every page behind the shell redirects there. On the
 * default single-user deployment nothing requires a credential, so
 * the guard never fires.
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
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { api } from "@/lib/api";
import { getSession, rememberDestination } from "@/lib/auth";

// Re-exported: `ErrorState` is part of this module's public
// surface (tests and the router's error component use it).
export { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";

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
  import("@/features/dashboard/DashboardPage").then((m) => ({
    default: m.DashboardPage,
  })),
);
const JobsPage = lazyPage(() =>
  import("@/features/jobs/JobsPage").then((m) => ({ default: m.JobsPage })),
);
const JobDetailsPage = lazyPage(() =>
  import("@/features/jobs/JobDetailsPage").then((m) => ({
    default: m.JobDetailsPage,
  })),
);
const ApplicationsPage = lazyPage(() =>
  import("@/features/applications/ApplicationsPage").then((m) => ({
    default: m.ApplicationsPage,
  })),
);
const ReviewPage = lazyPage(() =>
  import("@/features/applications/ReviewPage").then((m) => ({
    default: m.ReviewRoute,
  })),
);
const BrowserView = lazyPage(() =>
  import("@/features/applications/BrowserView").then((m) => ({
    default: m.BrowserRoute,
  })),
);
const ProfilePage = lazyPage(() =>
  import("@/features/profile/ProfilePage").then((m) => ({
    default: m.ProfilePage,
  })),
);
const ResumesPage = lazyPage(() =>
  import("@/features/resumes/ResumesPage").then((m) => ({
    default: m.ResumesPage,
  })),
);
const AnswerBankPage = lazyPage(() =>
  import("@/features/answer-bank/AnswerBankPage").then((m) => ({
    default: m.AnswerBankPage,
  })),
);
const SettingsPage = lazyPage(() =>
  import("@/features/settings/SettingsPage").then((m) => ({ default: m.SettingsPage })),
);
const AnalyticsPage = lazyPage(() =>
  import("@/pages/AnalyticsPage").then((m) => ({ default: m.AnalyticsPage })),
);
const SearchCopilotPage = lazyPage(() =>
  import("@/features/assistant/SearchCopilotPage").then((m) => ({
    default: m.SearchCopilotPage,
  })),
);
const WorkspacePage = lazyPage(() =>
  import("@/features/workspace/WorkspacePage").then((m) => ({
    default: m.WorkspacePage,
  })),
);
const DecisionsPage = lazyPage(() =>
  import("@/features/decisions/DecisionsPage").then((m) => ({
    default: m.DecisionsPage,
  })),
);
const ActivityPage = lazyPage(() =>
  import("@/features/activity/ActivityPage").then((m) => ({
    default: m.ActivityPage,
  })),
);
const OnboardingPage = lazyPage(() =>
  import("@/features/onboarding/OnboardingPage").then((m) => ({
    default: m.OnboardingPage,
  })),
);
const OnboardingPreferencesPage = lazyPage(() =>
  import("@/features/onboarding/PreferencesPage").then((m) => ({
    default: m.OnboardingPreferencesPage,
  })),
);
const LoginPage = lazyPage(() =>
  import("@/features/auth/LoginPage").then((m) => ({ default: m.LoginPage })),
);
const AutomationPage = lazyPage(() =>
  import("@/features/automation/AutomationPage").then((m) => ({
    default: m.AutomationPage,
  })),
);
const ConnectionsPage = lazyPage(() =>
  import("@/features/connections/ConnectionsPage").then((m) => ({
    default: m.ConnectionsPage,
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
  /**
   * A token-protected deployment keeps the shell itself behind the sign-in.
   *
   * The session was resolved once in `main.tsx` before the first render, so
   * this reads a settled store rather than racing a request: a guard that ran
   * before the answer arrived would bounce a signed-in candidate to the login
   * page on every reload. On the default single-user deployment `required` is
   * false and this never fires at all.
   */
  beforeLoad: ({ location }) => {
    const session = getSession();
    if (!session.required || session.authenticated) return;
    // Remember the path being refused so a sign-in returns the candidate to
    // it rather than to the dashboard.
    rememberDestination(location.pathname);
    // TanStack Router signals a redirect by throwing a
    // Response object, which the router catches; it is
    // not an Error, so the lint rule does not apply.
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({ to: "/login", replace: true });
  },
  component: AppShell,
});

/**
 * `/login`, deliberately outside the shell: a sign-in screen inside a
 * navigation shell for pages the candidate cannot yet open is a lie about
 * what is available.
 */
const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/login",
  component: LoginPage,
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
  loginRoute,
  shellRoute.addChildren([
    indexRoute,
    onboardingIndexRoute,
    child("jobs", JobsPage),
    child("jobs/$id", JobDetailsPage),
    child("automation", AutomationPage),
    child("applications", ApplicationsPage),
    child("applications/$id/review", ReviewPage),
    child("applications/$id/browser", BrowserView),
    child("profile", ProfilePage),
    child("resumes", ResumesPage),
    child("answer-bank", AnswerBankPage),
    child("settings", SettingsPage),
    child("connections", ConnectionsPage),
    child("analytics", AnalyticsPage),
    child("assistant", SearchCopilotPage),
    child("workspace", WorkspacePage),
    child("decisions", DecisionsPage),
    child("activity", ActivityPage),
    // Static before dynamic: `/onboarding/preferences` is the advanced
    // sections page, not a wizard step, and must win over `$step`.
    child("onboarding/preferences", OnboardingPreferencesPage),
    child("onboarding/$step", OnboardingPage),
  ]),
]);

/** Every navigable path, as a closed union. */
export const APP_ROUTE_PATHS = [
  "/",
  "/login",
  "/workspace",
  "/jobs",
  "/jobs/$id",
  "/automation",
  "/applications",
  "/applications/$id/review",
  "/applications/$id/browser",
  "/profile",
  "/resumes",
  "/answer-bank",
  "/settings",
  "/connections",
  "/analytics",
  "/assistant",
  "/decisions",
  "/activity",
  "/onboarding",
  "/onboarding/preferences",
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
