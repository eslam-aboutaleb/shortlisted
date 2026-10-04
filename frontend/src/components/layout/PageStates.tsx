/**
 * Compatibility re-export (plan F1, Task 4).
 *
 * The shared page states moved to
 * `components/ui/page-states.tsx`, next to the
 * primitives and composed patterns they build on.
 * This module re-exports them so existing
 * importers (the router and the pages) keep
 * working unchanged.
 */

export {
  EmptyState,
  ErrorState,
  LoadingState,
} from "@/components/ui/page-states";
