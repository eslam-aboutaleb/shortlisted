/** Retire only this app's historical MSW registration, preserving other workers. */
export async function retireTestWorker(base: URL): Promise<boolean> {
  if (!("serviceWorker" in navigator)) return false;
  const workers = navigator.serviceWorker;
  const historicalScript = new URL("mockServiceWorker.js", base);
  const matches = (worker: ServiceWorker | null): boolean => {
    if (!worker) return false;
    const script = new URL(worker.scriptURL);
    return (
      script.origin === historicalScript.origin &&
      script.pathname === historicalScript.pathname
    );
  };
  const registrations = await workers.getRegistrations();
  const controller = workers.controller;
  const controlledElsewhere = registrations.some(
    (registration) =>
      registration.scope !== base.href && registration.active === controller,
  );
  const controlled = matches(controller) && !controlledElsewhere;
  for (const registration of registrations) {
    if (
      registration.scope === base.href &&
      [registration.active, registration.waiting, registration.installing].some(matches)
    ) {
      await registration.unregister();
    }
  }
  // Unregistering does not release the current document's controller. A fresh
  // navigation must happen before authentication or any candidate API request.
  return controlled;
}
