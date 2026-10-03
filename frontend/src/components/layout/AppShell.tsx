/**
 * Application shell.
 *
 * Accessibility baseline (sub-plan 1.5.6):
 *  - a skip link to the main landmark, because a sidebar with seven items is
 *    tedious to tab past on every page;
 *  - explicit `banner` / `navigation` / `main` landmarks, so a screen reader can
 *    jump between regions;
 *  - the active route marked with `aria-current="page"`, not colour alone;
 *  - agent status conveyed by text plus a shape, never by hue on its own.
 */

import { useEffect, useState, type ReactNode } from "react";
import { Link, Outlet, useRouterState } from "@tanstack/react-router";

import { AgentStatusIndicator } from "@/components/layout/AgentStatusIndicator";
// Type-only import: `@/router` imports this module, so a value import here
// would close a runtime cycle.
import type { AppRoutePath } from "@/router";

interface NavItem {
  readonly to: AppRoutePath;
  readonly label: string;
}

// `satisfies` is the compile-time guard: adding a nav entry with a path that is
// not in `APP_ROUTE_PATHS` fails the build.
const NAV_ITEMS = [
  { to: "/", label: "Dashboard" },
  { to: "/jobs", label: "Jobs" },
  { to: "/applications", label: "Applications" },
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

export function AppShell() {
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const [pauseRequested, setPauseRequested] = useState(false);

  // The pause control is a stub until Phase 8 wires the real queue flags. It
  // still has to be a real button so the affordance is keyboard-reachable and
  // the header layout does not shift when it becomes live.
  useEffect(() => {
    if (!pauseRequested) return;
    const timer = setTimeout(() => setPauseRequested(false), 4_000);
    return () => clearTimeout(timer);
  }, [pauseRequested]);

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
        </nav>

        <div className="flex min-w-0 flex-1 flex-col">
          <header
            role="banner"
            className="flex h-[var(--header-height)] shrink-0 items-center justify-between gap-4 border-b border-border-subtle bg-raised px-4"
          >
            <div className="flex items-center gap-3">
              <Link to="/" className="text-sm font-semibold md:hidden">
                Job Agent
              </Link>
              <AgentStatusIndicator />
            </div>

            <div className="flex items-center gap-3">
              <span aria-live="polite" className="sr-only">
                {pauseRequested ? "Pause requested" : "Agent running"}
              </span>
              <button
                type="button"
                onClick={() => setPauseRequested((value) => !value)}
                aria-pressed={pauseRequested}
                className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
              >
                {pauseRequested ? "Resume agent" : "Pause agent"}
              </button>
            </div>
          </header>

          <main
            id="main-content"
            tabIndex={-1}
            className="min-w-0 flex-1 p-6 focus:outline-none"
          >
            <Outlet />
          </main>
        </div>
      </div>

      <MobileNav />
    </div>
  );
}

function MobileNav() {
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  return (
    // Both navigations are in the DOM at every breakpoint, so the compact one
    // needs a distinct name: two landmarks called "Primary" are ambiguous for
    // a screen-reader user navigating by landmark.
    <nav
      aria-label="Primary (compact)"
      className="fixed inset-x-0 bottom-0 z-20 border-t border-border-subtle bg-raised md:hidden"
    >
      <ul className="flex overflow-x-auto">
        {NAV_ITEMS.map((item) => {
          const active =
            item.to === "/" ? pathname === "/" : pathname.startsWith(item.to);
          return (
            <li key={item.to} className="flex-1">
              <Link
                to={linkPath(item.to)}
                aria-current={active ? "page" : undefined}
                className={[
                  "block px-2 py-3 text-center text-xs",
                  active ? "font-semibold text-primary" : "text-secondary",
                ].join(" ")}
              >
                {item.label}
              </Link>
            </li>
          );
        })}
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
          <p className="mt-1 text-sm text-secondary">{description}</p>
        ) : null}
      </div>
      {actions ? <div className="flex gap-2">{actions}</div> : null}
    </div>
  );
}
