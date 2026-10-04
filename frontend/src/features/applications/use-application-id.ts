/**
 * Reading the application id out of the route.
 *
 * This project deliberately ships no global `Register`
 * augmentation (see the note in `router.tsx`: augmenting
 * `router-core` is circular and leaves `Link` untyped), so
 * `useParams` resolves to its untyped fallback and hands back
 * `any`. Rather than letting `any` reach a page - where it would
 * become an unchecked `applicationId` and every query key with
 * it - the id is narrowed once, here, and every other caller
 * gets a `string`.
 */

import { useParams } from "@tanstack/react-router";

export type ApplicationRoute =
  | "/shell/applications/$id/review"
  | "/shell/applications/$id/browser";

export function useApplicationId(route: ApplicationRoute): string {
  const params = useParams({ from: route } as never) as unknown;
  const id = (params as { id?: unknown }).id;
  return typeof id === "string" ? id : "";
}