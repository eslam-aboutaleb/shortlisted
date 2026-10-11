/**
 * The auth feature's API calls.
 *
 * Thin wrappers over the shared client's `auth` section. The sign-in screen
 * reads better calling `signIn(...)` than reaching into the API client, and if
 * the session endpoints ever grow a second consumer this is where the handling
 * they share belongs.
 *
 * The session read is deliberately absent: it belongs to the bootstrap in
 * `lib/auth`, which no page owns and which therefore cannot be a page's
 * responsibility to remember.
 */

import { api, type SessionResponse } from "@/lib/api";

/** Exchange an email address and password for a session token. */
export function signIn(email: string, password: string): Promise<SessionResponse> {
  return api.auth.login(email, password);
}

/** Ask the server to drop the token this browser is presenting. */
export function signOut(): Promise<void> {
  return api.auth.logout();
}
