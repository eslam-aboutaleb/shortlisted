/**
 * Session state and the credential store.
 *
 * Two things are kept here rather than in a React tree, and both for the
 * same reason: the router guard reads the session synchronously inside
 * `beforeLoad`, which runs before any component has mounted.
 *
 *  - **The token.** It lives in `localStorage` under one key so a reload is
 *    still signed in, and it is handed to the API client the moment it is
 *    written, so the next request carries it without waiting for a component
 *    to mount - the event stream included, which is opened with `fetch` and
 *    has no React context to restore a token from. A browser that refuses
 *    storage is not an error: the token degrades to the client's own copy for
 *    the life of the tab.
 *  - **The session.** `main.tsx` resolves it once, before the first render,
 *    because a guard that ran before the answer arrived would bounce a
 *    signed-in candidate to `/login` on every reload.
 *
 * The store is a module rather than React context for the same reason: the
 * API client consults it to drop a credential the server has refused, and
 * that happens far from any component.
 */

import { api, getApiToken, setApiToken, type SessionResponse } from "@/lib/api";

/** The one key the browser stores the session token under. */
export const TOKEN_STORAGE_KEY = "job-agent.token";

/** The session as the store holds it: the server's answer minus its token. */
export type SessionState = Omit<SessionResponse, "token">;

/**
 * The state before any session has been read.
 *
 * `required: false` is deliberate: an unread session must not lock the
 * candidate out of their own app, and a network failure at bootstrap falls
 * back to exactly this. Each page then surfaces its own error, which is
 * where an error belongs.
 */
const ANONYMOUS_SESSION: SessionState = {
  mode: "local_single_user",
  required: false,
  authenticated: false,
  candidate_id: null,
  display_name: null,
};

let session: SessionState = ANONYMOUS_SESSION;
const listeners = new Set<() => void>();

/** The session as last read. Stable between reads, so it is a safe snapshot. */
export function getSession(): SessionState {
  return session;
}

/** Replace the stored session and tell every subscriber. */
export function setSession(next: SessionState): void {
  session = next;
  for (const listener of listeners) listener();
}

/** Subscribe to session changes, in the shape `useSyncExternalStore` wants. */
export function subscribeSession(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * One storage transaction against a browser that may refuse it.
 *
 * `window.localStorage` is not a guarantee. A private window, a blocked
 * cookie jar, a server-side render and a jsdom build with no storage quota
 * all withhold it - and they withhold it differently: some throw when the
 * property is read, some answer `undefined`, and some accept the read and
 * refuse only the write. Reading a key off it without checking is a crash on
 * the app's first line, so every access goes through here, and a browser that
 * refuses storage loses nothing but the persistence.
 *
 * `null` is the answer to a transaction that could not be attempted at all.
 */
function withStorage<T>(transaction: (store: Storage) => T): T | null {
  if (typeof window === "undefined") return null;
  try {
    const store = window.localStorage;
    return store ? transaction(store) : null;
  } catch {
    // Thrown by the property access itself (private mode) or by the write it
    // is refusing (a full quota).
    return null;
  }
}

/**
 * The credential this tab is presenting.
 *
 * Storage first, because a reload should still be signed in. The client's own
 * copy second, because that is what this tab is left holding when no browser
 * storage answered: a token that degrades to memory still authenticates every
 * request this tab makes, it simply does not outlive the tab.
 */
export function loadToken(): string {
  return withStorage((store) => store.getItem(TOKEN_STORAGE_KEY)) ?? getApiToken();
}

/** Store a token and put it to work immediately. */
export function saveToken(token: string): void {
  withStorage((store) => store.setItem(TOKEN_STORAGE_KEY, token));
  // Applied even when nothing could be persisted, so a browser that refuses
  // storage still signs this tab in; the next tab starts from the sign-in
  // page, which is the honest consequence of refusing to store a credential.
  setApiToken(token);
}

/** Forget a token, on disk and in the client. */
export function clearToken(): void {
  withStorage((store) => store.removeItem(TOKEN_STORAGE_KEY));
  setApiToken("");
}

/**
 * Store what a successful session call returned.
 *
 * The server's answer is authoritative about the credential: a response
 * that carries no token and does not authenticate is telling us the stored
 * one is dead, and presenting it again would only earn the same 401 on
 * every later request.
 */
export function applySession(response: SessionResponse): void {
  if (response.token) {
    saveToken(response.token);
  } else if (!response.authenticated) {
    clearToken();
  }
  setSession({
    mode: response.mode,
    required: response.required,
    authenticated: response.authenticated,
    candidate_id: response.candidate_id,
    display_name: response.display_name,
  });
}

/**
 * End the session on this device.
 *
 * `mode` and `required` survive it: they describe the deployment, not the
 * visitor, so a sign-out must still leave the router guarding the shell.
 */
export function endSession(): void {
  const scope = `job-agent.assistant-history.v1.${session.candidate_id ?? "local"}`;
  for (const name of ["localStorage", "sessionStorage"] as const) {
    try {
      const store = window[name];
      const keys = Array.from({ length: store.length }, (_, index) => store.key(index));
      for (const key of keys)
        if (key && (key === scope || key.startsWith(`${scope}:`))) store.removeItem(key);
    } catch {
      /* Restricted browser storage is optional. */
    }
  }
  clearToken();
  setSession({
    ...session,
    authenticated: false,
    candidate_id: null,
    display_name: null,
  });
}

/**
 * Where a sign-in should return to.
 *
 * The guard remembers the path it was refusing, so a candidate who followed
 * a link to one job lands back on that job rather than on the dashboard. It
 * is held here rather than in the URL because this project cannot declare a
 * search parameter on a route (see the note in `router.tsx`), and a
 * redirect target read back out of a URL would have to be validated against
 * open redirects for no gain.
 */
let destinationAfterSignIn: string | null = null;

/** Remember `path` as the destination for the next successful sign-in. */
export function rememberDestination(path: string): void {
  destinationAfterSignIn = path;
}

/** Take the remembered destination, or `fallback` when there is none. */
export function consumeDestination(fallback = "/"): string {
  const destination = destinationAfterSignIn ?? fallback;
  destinationAfterSignIn = null;
  return destination;
}

/** How long the bootstrap read waits before it gives up and renders anyway. */
const SESSION_READ_TIMEOUT_MS = 5_000;

/**
 * Read the session once, before the first render.
 *
 * The wait is bounded because a bootstrap read must never hold the app
 * hostage: a network that never answers gets the anonymous default, and the
 * pages report their own trouble. An abandoned request is harmless - it
 * answers into a store nobody is waiting on any more.
 */
export async function loadAuthSession(): Promise<SessionState> {
  let answered = false;
  const read = api.auth.session().then(
    (response) => {
      answered = true;
      applySession(response);
    },
    () => {
      // The anonymous default below is the answer to a read that failed.
    },
  );
  await Promise.race([read, delay(SESSION_READ_TIMEOUT_MS)]);
  if (!answered) setSession(ANONYMOUS_SESSION);
  return getSession();
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}
