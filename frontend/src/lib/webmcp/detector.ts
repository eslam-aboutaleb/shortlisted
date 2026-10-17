import type { WebMcpModelContext } from "./types";
export function isWebMcpSupported(): boolean {
  return (
    typeof document !== "undefined" &&
    typeof document.modelContext?.registerTool === "function"
  );
}
export function getWebMcpContext(): WebMcpModelContext | null {
  return isWebMcpSupported() ? (document.modelContext ?? null) : null;
}
