/** Experimental API verified against upstream WebMCP on 2026-10-17. */
export interface WebMcpToolDefinition {
  name: string;
  description: string;
  inputSchema: {
    type: "object";
    properties?: Record<string, unknown>;
    required?: string[];
    additionalProperties?: boolean;
  };
  execute: (input: Record<string, unknown>) => Promise<Record<string, unknown>>;
}
export interface WebMcpModelContext {
  registerTool: (
    tool: WebMcpToolDefinition,
    options: { signal: AbortSignal },
  ) => Promise<void>;
}
declare global {
  interface Document {
    modelContext?: WebMcpModelContext;
  }
}
