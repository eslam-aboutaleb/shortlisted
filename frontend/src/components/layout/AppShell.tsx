/**
 * Application shell.
 *
 * Accessibility baseline:
 *  - a skip link to the main landmark, because a sidebar is tedious to tab
 *    past on every page;
 *  - explicit `banner` / `navigation` / `main` landmarks, so a screen reader can
 *    jump between regions;
 *  - the active route marked with `aria-current="page"`, not colour alone;
 *  - agent status conveyed by text plus a shape, never by hue on its own.
 */

import {
  useCallback,
  useEffect,
  useSyncExternalStore,
  useState,
  type ReactNode,
} from "react";
import { Link, Outlet, useNavigate, useRouterState } from "@tanstack/react-router";

import { AgentStatusIndicator } from "@/components/layout/AgentStatusIndicator";
// Type-only import: `@/router` imports this module, so a value import here
// would close a runtime cycle.
import type { AppRoutePath } from "@/router";
import { endSession, getSession, subscribeSession } from "@/lib/auth";
import { signOut } from "@/features/auth/api";
// The setup rule lives with the dashboard's first run rather than in this
// module because the shell may not grow a module of its own, and one rule
// read from two places is the only kind that stays true: the nav entry and
// the first-run panel must never disagree about what setup is missing.
import {
  isOnboardingRoute,
  setupEntryStep,
  UNKNOWN_SETUP,
  useSetupStatus,
} from "@/features/dashboard/setup-status";

interface NavItem {
  readonly to: AppRoutePath;
  readonly label: string;
}

// `satisfies` is the compile-time guard: adding a nav entry with a path that is
// not in `APP_ROUTE_PATHS` fails the build.
const NAV_ITEMS = [
  { to: "/", label: "Dashboard" },
  { to: "/jobs", label: "Jobs" },
  { to: "/assistant", label: "Search assistant" },
  { to: "/applications", label: "Applications" },
  { to: "/analytics", label: "Analytics" },
  { to: "/profile", label: "Profile" },
  { to: "/resumes", label: "Resumes" },
  { to: "/answer-bank", label: "Answer Bank" },
  { to: "/settings", label: "Settings" },
] as const satisfies readonly NavItem[];

/**
 * `Link`'s `to` prop resolves against the global `Register` interface, which
 * this project cannot augment (see the note in `router.tsx`). The path is
 * already checked by `satisfies` above, so the cast only re-widens an already
 * validated value.
 */
const linkPath = (path: AppRoutePath) => path as never;

/**
 * A step of the onboarding wizard, which `APP_ROUTE_PATHS` does not list
 * because the route is a parameter: `/onboarding/$step`.
 *
 * The wizard itself links the same way (`WizardShell`'s step indicator), so
 * this cast is the shell's own use of a route the router already declares.
 */
const onboardingStep = (step: number) => `/onboarding/${step}` as never;

export function AppShell() {
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  // Subscribed rather than read once: a sign-in or a refused credential must
  // change the header without a reload.
  const session = useSyncExternalStore(subscribeSession, getSession);
  const navigate = useNavigate();

  /**
   * Sign out.
   *
   * The server is told first so it can drop the token, but the local session
   * ends either way: a control that did nothing because the network was down
   * would leave someone signed in on a device they asked to be signed out of.
   * Where the app goes next is the router's decision, not this button's.
   */
  const onSignOut = useCallback(() => {
    void (async () => {
      try {
        await signOut();
      } catch {
        // The local session is ended regardless.
      }
      endSession();
      void navigate({ to: "/" });
    })();
  }, [navigate]);

  // The default single-user deployment has no account to sign out of, so the
  // control is not rendered there at all rather than being greyed out.
  const signedIn = session.authenticated && session.candidate_id !== null;

  /**
   * A credential the server has refused sends the candidate to the sign-in.
   *
   * `lib/auth` drops the token and ends the session the moment the API refuses
   * one, which leaves the shell signed out on a deployment that requires a
   * credential. The route guard catches that state on the next navigation; an
   * effect catches it now, so nobody is left reading a "Sign in required"
   * error until they happen to click something. The default single-user
   * deployment never reports `required`, so this never fires there at all.
   */
  useEffect(() => {
    if (session.required && !session.authenticated) {
      void navigate({ to: "/login" });
    }
  }, [session, navigate]);

  return (
    <div className="min-h-screen bg-canvas text-primary">
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>

      <div className="flex min-h-screen">
        <nav
          aria-label="Primary"
          className="hidden w-[var(--sidebar-width)] shrink-0 border-r border-border-subtle bg-sunken md:block"
        >
          <div className="p-4">
            <p className="text-sm font-semibold">Job Agent</p>
            <p className="text-xs text-muted-safe">Local &middot; single candidate</p>
          </div>
          <ul className="flex flex-col gap-1 px-2">
            {NAV_ITEMS.map((item) => {
              const active =
                item.to === "/"
                  ? pathname === "/"
                  : pathname === item.to || pathname.startsWith(`${item.to}/`);
              return (
                <li key={item.to}>
                  <Link
                    to={linkPath(item.to)}
                    aria-current={active ? "page" : undefined}
                    className={[
                      "block rounded-md px-3 py-2 text-sm transition-colors",
                      active
                        ? "bg-accent-subtle font-semibold text-primary"
                        : "text-secondary hover:bg-surface-sunken",
                    ].join(" ")}
                  >
                    {item.label}
                  </Link>
                </li>
              );
            })}
          </ul>
          <SetupEntry pathname={pathname} variant="sidebar" />
        </nav>

        <div className="flex min-w-0 flex-1 flex-col">
          <header
            role="banner"
            className="sticky top-0 z-30 flex h-[var(--header-height)] shrink-0 items-center justify-between gap-4 border-b border-border-subtle bg-raised/95 px-4 backdrop-blur"
          >
            <div className="flex items-center gap-3">
              <Link to="/" className="text-sm font-semibold md:hidden">
                Job Agent
              </Link>
              <button
                type="button"
                aria-expanded={mobileMenuOpen}
                aria-controls="mobile-primary-navigation"
                onClick={() => setMobileMenuOpen((open) => !open)}
                className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken md:hidden"
              >
                {mobileMenuOpen ? "Close menu" : "Menu"}
              </button>
              <AgentStatusIndicator />
            </div>

            <div className="flex items-center gap-3">
              <Link
                to={linkPath("/settings")}
                className="hidden rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken sm:inline-flex"
              >
                Search settings
              </Link>
              {signedIn ? (
                <>
                  {session.display_name ? (
                    <span className="hidden max-w-40 truncate text-sm text-secondary sm:inline">
                      {session.display_name}
                    </span>
                  ) : null}
                  <button
                    type="button"
                    onClick={onSignOut}
                    className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
                  >
                    Sign out
                  </button>
                </>
              ) : null}
            </div>
          </header>

          <MobileNav
            open={mobileMenuOpen}
            pathname={pathname}
            onNavigate={() => setMobileMenuOpen(false)}
          />

          <main
            id="main-content"
            tabIndex={-1}
            className="mx-auto min-w-0 w-full max-w-7xl flex-1 px-4 py-6 pb-10 focus:outline-none sm:px-6 sm:py-8 lg:px-8"
          >
            <Outlet />
          </main>
        </div>
      </div>
    </div>
  );
}

function MobileNav({
  open,
  pathname,
  onNavigate,
}: {
  open: boolean;
  pathname: string;
  onNavigate: () => void;
}) {
  return (
    <>
      <nav
        id="mobile-primary-navigation"
        aria-label="Primary"
        hidden={!open}
        className="border-b border-border-subtle bg-raised px-4 py-3 md:hidden"
      >
        <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {NAV_ITEMS.map((item) => {
            const active =
              item.to === "/" ? pathname === "/" : pathname.startsWith(item.to);
            return (
              <li key={item.to}>
                <Link
                  to={linkPath(item.to)}
                  aria-current={active ? "page" : undefined}
                  onClick={onNavigate}
                  className={[
                    "block rounded-md px-3 py-2 text-sm",
                    active
                      ? "bg-accent-subtle font-semibold text-primary"
                      : "text-secondary hover:bg-surface-sunken",
                  ].join(" ")}
                >
                  {item.label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      {/* Beside the panel rather than inside it: the panel is the
          candidate's destinations, and onboarding is a setup action that
          opens and closes with the menu like the rest of it. */}
      <SetupEntry
        pathname={pathname}
        onNavigate={onNavigate}
        variant="panel"
        open={open}
      />
    </>
  );
}

/**
 * The setup entry: onboarding is a setup action, not a work queue.
 *
 * It was a route nobody could find - eight steps behind a direct link -
 * and it does not belong in `NAV_ITEMS` either: a candidate who finishes
 * setup once has no reason to be reminded of it every day. So it gets a
 * group of its own at the end of the navigation, named by what it does:
 *
 *  - **"Finish setting up"** while setup is incomplete, opening the
 *    wizard's first step.
 *  - **"Edit search setup"** once it is done, opening the wizard at the
 *    step that names what to search for.
 *
 * It is rendered on the dashboard alone, which is the product's first-run
 * surface: the candidate who has not finished setup lands there, and a
 * route that already owns their attention - the application review, the
 * posting they are reading - is not a place to send them off to fill in a
 * form. Inside the wizard, the wizard's own step indicator is the
 * navigation, so the shell neither reads the setup state nor repeats it.
 *
 * The label comes from `setup-status`, which reads the profile and the
 * preferences the backend already holds. A read that failed, or one still
 * in flight, is not a claim: the entry keeps offering the route and does
 * not insist setup is unfinished, because nobody checked. The read is one
 * cached pair of requests shared with the dashboard's first-run panel, and
 * a failure in it cannot break the shell.
 *
 * This is deliberately not the header's "Search settings", which opens the
 * preferences page: onboarding is CV and profile setup, the settings page
 * is the filters, and a candidate who confuses the two edits the wrong
 * thing.
 */
function SetupEntry({
  pathname,
  onNavigate,
  variant,
  open,
}: {
  pathname: string;
  onNavigate?: () => void;
  variant: "sidebar" | "panel";
  /** The panel variant is collapsed with the menu that opened it. */
  open?: boolean;
}) {
  // The dashboard is the only route that renders this entry, so the route
  // it opens is never the current one and there is no active state to mark.
  const insideWizard = isOnboardingRoute(pathname);
  const setup = useSetupStatus({ enabled: !insideWizard && pathname === "/" });
  if (insideWizard || pathname !== "/") return null;

  const status = setup.data ?? UNKNOWN_SETUP;
  const step = setupEntryStep(status);
  const sidebar = variant === "sidebar";

  return (
    <nav
      aria-label="Setup"
      hidden={sidebar ? undefined : !open}
      className={
        sidebar
          ? "mt-4 border-t border-border-subtle px-2 pt-3"
          : "border-b border-border-subtle bg-raised px-4 py-3 md:hidden"
      }
    >
      <h2
        className={
          sidebar
            ? "px-3 pb-1 text-xs font-semibold uppercase tracking-wide text-muted-safe"
            : "pb-1 text-xs font-semibold uppercase tracking-wide text-muted-safe"
        }
      >
        Setup
      </h2>
      <ul className={sidebar ? "flex flex-col gap-1 px-2" : undefined}>
        <li>
          <Link
            to={onboardingStep(step)}
            onClick={onNavigate}
            className="block rounded-md px-3 py-2 text-sm text-secondary hover:bg-surface-sunken"
          >
            {status.state === "incomplete" ? "Finish setting up" : "Edit search setup"}
          </Link>
        </li>
      </ul>
    </nav>
  );
}

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {description ? (
          <p className="mt-1 max-w-2xl text-sm leading-6 text-secondary">{description}</p>
        ) : null}
      </div>
      {actions ? <div className="flex gap-2">{actions}</div> : null}
    </div>
  );
}
