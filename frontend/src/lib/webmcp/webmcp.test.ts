import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import {
  createApplicationWebMcpTools,
  getActiveWebMcpToolNames,
  isWebMcpSupported,
  registerAppWebMcpTools,
  unregisterAppWebMcpTools,
} from "./index";
import type { WebMcpToolDefinition } from "./types";

afterEach(() => {
  unregisterAppWebMcpTools();
  delete document.modelContext;
  vi.restoreAllMocks();
});
async function flush() {
  await Promise.resolve();
  await Promise.resolve();
}

describe("WebMCP publisher", () => {
  it("keeps ordinary UI usable when the browser API is absent", () => {
    expect(isWebMcpSupported()).toBe(false);
    expect(() => registerAppWebMcpTools()()).not.toThrow();
  });
  it("publishes only real reads even when callers request unsupported mutations", () => {
    const names = createApplicationWebMcpTools({ enableMutations: true }).map(
      (tool) => tool.name,
    );
    expect(names).toEqual(["list_application_statuses", "inspect_application"]);
  });
  it("cleans up registrations with AbortSignal and isolates stale React cleanup", async () => {
    const registered = new Map<string, WebMcpToolDefinition>();
    document.modelContext = {
      registerTool: vi.fn((tool, { signal }) => {
        registered.set(tool.name, tool);
        signal.addEventListener("abort", () => {
          if (registered.get(tool.name) === tool) registered.delete(tool.name);
        });
        return Promise.resolve();
      }),
    };
    const firstCleanup = registerAppWebMcpTools();
    await flush();
    expect(getActiveWebMcpToolNames()).toHaveLength(2);
    const secondCleanup = registerAppWebMcpTools();
    await flush();
    firstCleanup();
    expect(registered.size).toBe(2);
    expect(getActiveWebMcpToolNames()).toHaveLength(2);
    secondCleanup();
    expect(registered.size).toBe(0);
  });
  it("does not report a rejected async registration as supported", async () => {
    document.modelContext = {
      registerTool: vi.fn().mockRejectedValue(new Error("NotAllowedError")),
    };
    registerAppWebMcpTools();
    await flush();
    expect(getActiveWebMcpToolNames()).toEqual([]);
  });
  it("returns actual owned status without manufacturing a submission request", async () => {
    const get = vi.spyOn(api, "getApplication").mockResolvedValue({
      application_id: "owned",
      status: "READY_FOR_REVIEW",
      mode: "PREPARE_ONLY",
    } as Awaited<ReturnType<typeof api.getApplication>>);
    const inspect = createApplicationWebMcpTools().find(
      (tool) => tool.name === "inspect_application",
    )!;
    const result = await inspect.execute({ application_id: "owned" });
    expect(result.status).toBe("READY_FOR_REVIEW");
    expect(result).not.toHaveProperty("submission_requested");
    expect(get).toHaveBeenCalledWith("owned");
    await expect(
      inspect.execute({ application_id: "owned", approved: true }),
    ).rejects.toThrow("Invalid application ID");
  });
});
