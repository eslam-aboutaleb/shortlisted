/**
 * Shared sticky action bar (plan 00).
 *
 * One positioning primitive so the Settings save bar
 * (plan 01) and the Review submit bar (plan 05) do not
 * each roll their own. Two implementations would drift
 * in z-index, backdrop treatment and border tone inside
 * a single release.
 *
 * The primitive owns positioning chrome only - the
 * sticky placement, the top border that separates the
 * bar from the content scrolling under it, and the
 * surface backdrop that keeps that content legible.
 * It does not own behaviour: which controls it carries
 * and what they do belong to the caller, because a
 * save bar and a submit bar gate different things.
 * That is why `children` is untyped beyond `ReactNode`
 * and there is no disabled or pending state here.
 *
 * `className` is merged last, after the defaults, so a
 * caller can bleed the bar to the content edge -
 * `-mx-4 sm:-mx-6 lg:-mx-8 px-4 sm:px-6 lg:px-8` -
 * without this component knowing its parent's padding
 * scale. `cn` runs `tailwind-merge`, so a caller's
 * padding wins and the default is deduped away.
 *
 * The chrome follows the header already in the codebase
 * (`AppShell.tsx:147`): a receding top border, an opaque
 * canvas at 95% over a blur, and a z-index deliberately
 * below the header's `z-30` so a pinned bar never covers
 * it. Deliberately no fixed height - it would occlude a
 * variable amount of content; consumers pad their scroll
 * container instead - and no `overflow` property in this
 * component or its ancestors, which would defeat
 * `position: sticky` outright.
 *
 * Its two consumers are the Settings save bar
 * (`SettingsPage.tsx`) and the Review submit bar
 * (`ReviewPage.tsx`): one shared primitive is what
 * keeps one release's two bars from drifting apart
 * in z-index, backdrop treatment and border tone.
 */

import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export function StickyActionBar({
  children,
  className,
}: {
  readonly children: ReactNode;
  readonly className?: string;
}) {
  return (
    <div
      className={cn(
        "sticky bottom-0 z-20 mt-4 border-t border-border-subtle bg-canvas/95 px-4 py-3 backdrop-blur",
        className,
      )}
    >
      {children}
    </div>
  );
}
