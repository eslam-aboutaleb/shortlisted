import { describe, expect, it } from "vitest";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import "@/test/render";

import { api, NetworkError, streamAGUIRun, type AGUIEvent } from "./api";

interface Seen {
  method: string;
  path: string;
  body: unknown;
}

/** Answer every request with `{}` and record what the client sent. */
function record(): Seen[] {
  const seen: Seen[] = [];
  server.use(
    http.all("*/api/*", async ({ request }) => {
      const text = await request.text();
      seen.push({
        method: request.method,
        path: new URL(request.url).pathname,
        body: text ? (JSON.parse(text) as unknown) : null,
      });
      return HttpResponse.json({});
    }),
  );
  return seen;
}

describe("api client request shapes", () => {
  const cases: Array<[string, () => Promise<unknown>, string, string, unknown]> = [
    [
      "register",
      () => api.auth.register("a@b.co", "pw", "Ada"),
      "POST",
      "/api/auth/register",
      {
        email: "a@b.co",
        password: "pw",
        display_name: "Ada",
      },
    ],
    [
      "nextApplicationTool",
      () => api.nextApplicationTool("app-1"),
      "GET",
      "/api/applications/app-1/next-tool",
      null,
    ],
    [
      "getApplicationConfirmation",
      () => api.getApplicationConfirmation("app-1"),
      "GET",
      "/api/applications/app-1/confirmation",
      null,
    ],
    [
      "getApplication",
      () => api.getApplication("app-1"),
      "GET",
      "/api/applications/app-1",
      null,
    ],
    [
      "getScreenshot",
      () => api.getScreenshot("app-1"),
      "GET",
      "/api/applications/app-1/screenshot",
      null,
    ],
    [
      "updateSettings",
      () => api.updateSettings({ version: 1 } as never),
      "PUT",
      "/api/settings",
      { version: 1 },
    ],
    [
      "createCareerFact",
      () => api.createCareerFact({ category: "project", title: "T", statement: "S" }),
      "POST",
      "/api/profile/facts",
      {
        category: "project",
        title: "T",
        statement: "S",
      },
    ],
    [
      "renderResumePdf",
      () => api.renderResumePdf("r1").catch(() => null),
      "POST",
      "/api/resumes/r1/pdf",
      null,
    ],
    ["getAnswerBank", () => api.getAnswerBank(), "GET", "/api/answer-bank", null],
    ["getBatch", () => api.getBatch("b1"), "GET", "/api/automation/batches/b1", null],
    [
      "getBatchItems",
      () => api.getBatchItems("b1"),
      "GET",
      "/api/automation/batches/b1/items",
      null,
    ],
    [
      "pauseBatch",
      () => api.pauseBatch("b1"),
      "POST",
      "/api/automation/batches/b1/pause",
      null,
    ],
    [
      "cancelBatch",
      () => api.cancelBatch("b1"),
      "POST",
      "/api/automation/batches/b1/cancel",
      null,
    ],
    [
      "resumeBatch",
      () => api.resumeBatch("b1"),
      "POST",
      "/api/automation/batches/b1/resume",
      null,
    ],
    [
      "getAssistantThread",
      () => api.getAssistantThread("t1"),
      "GET",
      "/api/assistant/threads/t1",
      null,
    ],
    [
      "configureConnection",
      () => api.configureConnection("browser", { enabled: true }),
      "POST",
      "/api/connections/browser/configure",
      { enabled: true },
    ],
    [
      "testBrowserFixture",
      () => api.testBrowserFixture(),
      "POST",
      "/api/connections/browser/functional-test",
      null,
    ],
    [
      "testConnection",
      () => api.testConnection("llm"),
      "POST",
      "/api/connections/llm/test",
      null,
    ],
    [
      "disconnectConnection",
      () => api.disconnectConnection("llm"),
      "POST",
      "/api/connections/llm/disconnect",
      null,
    ],
    [
      "deleteStandingFact",
      () => api.deleteStandingFact("notice period"),
      "DELETE",
      "/api/standing-facts/notice%20period",
      null,
    ],
  ];

  it.each(cases)(
    "%s sends the documented request",
    async (_name, call, method, path, body) => {
      const seen = record();
      await call();
      expect(seen).toHaveLength(1);
      expect(seen[0]).toMatchObject({ method, path });
      expect(seen[0]!.body).toEqual(body);
    },
  );

  it("omits an empty display name when registering", async () => {
    const seen = record();
    await api.auth.register("a@b.co", "pw");
    expect(seen[0]!.body).toEqual({ email: "a@b.co", password: "pw" });
  });

  it("rejects a decisions response that is not a list", async () => {
    server.use(
      http.get("*/api/decisions", () => HttpResponse.json({ decisions: "nope" })),
    );
    await expect(api.decisions()).rejects.toThrow(
      "Decisions returned an invalid response",
    );
  });

  it("returns the decisions list", async () => {
    server.use(
      http.get("*/api/decisions", () =>
        HttpResponse.json({ decisions: [{ kind: "exclude_company", subject: "Acme" }] }),
      ),
    );
    await expect(api.decisions()).resolves.toEqual([
      { kind: "exclude_company", subject: "Acme" },
    ]);
  });
});

function sseResponse(chunks: string[], init: ResponseInit = {}): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new HttpResponse(stream, {
    headers: { "Content-Type": "text/event-stream" },
    ...init,
  });
}

const INPUT = {
  threadId: "t",
  runId: "r",
  messages: [{ id: "m1", role: "user" as const, content: "hi" }],
};

describe("streamAGUIRun", () => {
  it("delivers each event, including frames split across chunks and CRLF separators", async () => {
    server.use(
      http.post("*/api/agentic/runs", () =>
        sseResponse([
          'data: {"type":"a","delta":"he',
          'llo"}\n\ndata: {"type":"b"}\r\n\r\n',
          'data: {"type":"c",\n',
          'data: "message":"x"}\n\n',
        ]),
      ),
    );
    const events: AGUIEvent[] = [];
    await streamAGUIRun(INPUT, (event) => events.push(event));
    expect(events.map((e) => e.type)).toEqual(["a", "b", "c"]);
    expect(events[0]!.delta).toBe("hello");
  });

  it("delivers a final frame that has no trailing blank line", async () => {
    server.use(
      http.post("*/api/agentic/runs", () => sseResponse(['data: {"type":"last"}'])),
    );
    const events: AGUIEvent[] = [];
    await streamAGUIRun(INPUT, (event) => events.push(event));
    expect(events).toEqual([{ type: "last" }]);
  });

  it("ignores comment-only blocks", async () => {
    server.use(
      http.post("*/api/agentic/runs", () =>
        sseResponse([": keep-alive\n\n", 'data: {"type":"x"}\n\n']),
      ),
    );
    const events: AGUIEvent[] = [];
    await streamAGUIRun(INPUT, (event) => events.push(event));
    expect(events).toEqual([{ type: "x" }]);
  });

  it("sends the run input as JSON and asks for an event stream", async () => {
    let seen: { accept: string | null; body: unknown } = { accept: null, body: null };
    server.use(
      http.post("*/api/agentic/runs", async ({ request }) => {
        seen = { accept: request.headers.get("accept"), body: await request.json() };
        return sseResponse([]);
      }),
    );
    await streamAGUIRun(INPUT, () => {});
    expect(seen.accept).toBe("text/event-stream");
    expect(seen.body).toEqual(INPUT);
  });

  it("turns a refused run into the server's problem", async () => {
    server.use(
      http.post("*/api/agentic/runs", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Nope",
            status: 403,
            code: "forbidden",
            detail: "Run refused",
          },
          { status: 403 },
        ),
      ),
    );
    await expect(streamAGUIRun(INPUT, () => {})).rejects.toMatchObject({
      message: expect.stringContaining("Run refused") as string,
    });
  });

  it("reports an unreachable API as a network error", async () => {
    server.use(http.post("*/api/agentic/runs", () => HttpResponse.error()));
    await expect(streamAGUIRun(INPUT, () => {})).rejects.toBeInstanceOf(NetworkError);
  });

  it("rethrows an abort as an abort, not as a network error", async () => {
    server.use(http.post("*/api/agentic/runs", () => sseResponse([])));
    const controller = new AbortController();
    controller.abort();
    await expect(streamAGUIRun(INPUT, () => {}, controller.signal)).rejects.toMatchObject(
      { name: "AbortError" },
    );
  });
});
