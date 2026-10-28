/** Registration uses the upstream AbortSignal lifecycle, including async failure. */
import { getWebMcpContext } from "./detector";
import { createApplicationWebMcpTools, type WebMcpToolOptions } from "./tools";
let current: { controller: AbortController; names: Set<string> } | null = null;
export function registerAppWebMcpTools(options: WebMcpToolOptions = {}): () => void {
  unregisterAppWebMcpTools();
  const context = getWebMcpContext();
  if (!context) return () => {};
  const registration = { controller: new AbortController(), names: new Set<string>() };
  current = registration;
  for (const tool of createApplicationWebMcpTools(options)) {
    void (async () => {
      try {
        await context.registerTool(tool, { signal: registration.controller.signal });
        if (!registration.controller.signal.aborted) registration.names.add(tool.name);
      } catch {
        /* Unsupported or denied registrations remain unavailable. */
      }
    })();
  }
  return () => {
    registration.controller.abort();
    registration.names.clear();
    if (current === registration) current = null;
  };
}
export function unregisterAppWebMcpTools(): void {
  current?.controller.abort();
  current?.names.clear();
  current = null;
}
export function getActiveWebMcpToolNames(): string[] {
  return [...(current?.names ?? [])];
}
