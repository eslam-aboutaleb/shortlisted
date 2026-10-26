import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";

import { createAppRouter } from "@/router";
import { QUERY_DEFAULTS } from "@/lib/queries";
import { loadAuthSession } from "@/lib/auth";
import { retireTestWorker } from "@/lib/retire-test-worker";
import "@/styles/globals.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: QUERY_DEFAULTS,
  },
});

const router = createAppRouter();

const container = document.getElementById("root");

async function bootstrap() {
  if (!container) throw new Error("#root is missing from index.html");

  if (import.meta.env.DEV && import.meta.env.MODE === "e2e") {
    const { bootstrapTestMocks } = await import("@/test/browser");
    await bootstrapTestMocks();
  } else if (
    await retireTestWorker(new URL(import.meta.env.BASE_URL, window.location.href))
  ) {
    window.location.reload();
    return;
  }

  // The session is read before the first render, not in a component: the
  // router guard reads the store synchronously inside `beforeLoad`, which
  // runs before anything mounts. A guard that raced this request would
  // bounce a signed-in candidate to the login page on every reload, and
  // one that treated an unread session as "sign in" would do it on the
  // default single-user deployment too.
  //
  // The call cannot hang the app or fail it: the wait is bounded and a
  // refused read resolves to the anonymous default, leaving every page to
  // report its own trouble.
  await loadAuthSession();

  createRoot(container).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StrictMode>,
  );
}

void bootstrap().catch(() => {
  // Cleanup failures must not allow a stale interceptor to serve candidate data.
  if (container) {
    const alert = document.createElement("p");
    alert.setAttribute("role", "alert");
    alert.textContent = "The app could not start safely. Reload to retry.";
    container.replaceChildren(alert);
  }
});
