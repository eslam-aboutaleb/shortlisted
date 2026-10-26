import { afterEach, expect, test, vi } from "vitest";
import { retireTestWorker } from "./retire-test-worker";

afterEach(() => vi.unstubAllGlobals());

function registration(scriptURL: string, scope = "https://app.test/") {
  return {
    active: { scriptURL },
    waiting: null,
    installing: null,
    scope,
    unregister: vi.fn().mockResolvedValue(true),
  };
}

test("unregisters only the historical app worker and requires reload when controlled", async () => {
  const historical = registration("https://app.test/mockServiceWorker.js?v=old");
  const unrelated = registration(
    "https://app.test/offline.js",
    "https://app.test/offline/",
  );
  const otherScope = registration(
    "https://app.test/mockServiceWorker.js",
    "https://app.test/other/",
  );
  vi.stubGlobal("navigator", {
    serviceWorker: {
      controller: historical.active,
      getRegistrations: vi.fn().mockResolvedValue([historical, unrelated, otherScope]),
    },
  });
  expect(await retireTestWorker(new URL("https://app.test/"))).toBe(true);
  expect(historical.unregister).toHaveBeenCalledOnce();
  expect(unrelated.unregister).not.toHaveBeenCalled();
  expect(otherScope.unregister).not.toHaveBeenCalled();
});

test("cleans waiting workers without reloading an unrelated controller", async () => {
  const historical = {
    ...registration("https://app.test/offline.js"),
    active: null,
    waiting: { scriptURL: "https://app.test/mockServiceWorker.js" },
  };
  vi.stubGlobal("navigator", {
    serviceWorker: {
      controller: { scriptURL: "https://app.test/offline.js" },
      getRegistrations: vi.fn().mockResolvedValue([historical]),
    },
  });
  expect(await retireTestWorker(new URL("https://app.test/"))).toBe(false);
  expect(historical.unregister).toHaveBeenCalledOnce();
});

test("supports deployments under a base path and browsers without service workers", async () => {
  vi.stubGlobal("navigator", {});
  expect(await retireTestWorker(new URL("https://app.test/app/"))).toBe(false);
  const historical = registration(
    "https://app.test/app/mockServiceWorker.js",
    "https://app.test/app/",
  );
  vi.stubGlobal("navigator", {
    serviceWorker: {
      controller: null,
      getRegistrations: vi.fn().mockResolvedValue([historical]),
    },
  });
  expect(await retireTestWorker(new URL("https://app.test/app/"))).toBe(false);
  expect(historical.unregister).toHaveBeenCalledOnce();
});

test("fails closed when registration cleanup fails", async () => {
  vi.stubGlobal("navigator", {
    serviceWorker: {
      controller: null,
      getRegistrations: vi.fn().mockRejectedValue(new Error("denied")),
    },
  });
  await expect(retireTestWorker(new URL("https://app.test/"))).rejects.toThrow("denied");
});

test("does not reload a document controlled by a worker at another scope", async () => {
  const otherScope = registration(
    "https://app.test/mockServiceWorker.js",
    "https://app.test/other/",
  );
  vi.stubGlobal("navigator", {
    serviceWorker: {
      controller: otherScope.active,
      getRegistrations: vi.fn().mockResolvedValue([otherScope]),
    },
  });
  expect(await retireTestWorker(new URL("https://app.test/"))).toBe(false);
  expect(otherScope.unregister).not.toHaveBeenCalled();
});
