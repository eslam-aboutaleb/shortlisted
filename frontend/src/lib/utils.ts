/**
 * `cn` — the single class combiner.
 *
 * `clsx` merges conditional classes; `tailwind-merge` dedupes
 * conflicting utilities so the last one wins. Every component in
 * `src/components/ui` builds its className through `cn`, so a
 * caller's override always beats the component default.
 */

import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
