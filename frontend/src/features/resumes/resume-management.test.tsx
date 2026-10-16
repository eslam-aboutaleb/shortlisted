/**
 * Resume management on the Resumes page (spec §26, §27).
 *
 * The page used to offer exactly one write: create a named version.
 * The candidate also owns the file itself, so a row can now open what
 * is actually stored, replace it, or delete it - and every one of
 * those is a request the backend is free to refuse.
 *
 * What is pinned here is that a refusal arrives in the backend's own
 * words rather than as a shrug. A 409 on a replace or a delete means
 * "delete the derived versions first", which is an instruction;
 * replacing it with "something went wrong" would leave the candidate
 * holding a file they cannot act on. The destructive confirmation is
 * held to the same standard: it names the resume, states what has to
 * be deleted first and that the action cannot be undone, before
 * anything is sent.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { problem } from "@/test/handlers";
import type { ResumeSummary } from "@/lib/api";

import { renderAt, waitForRoute } from "@/features/applications/test-render";

const ORIGINAL: ResumeSummary = {
  id: "resume-1",
  label: "Original CV",
  kind: "ORIGINAL",
  filename: "cv.pdf",
  content_hash: "hash-1",
  size_bytes: 1024,
  is_scanned: false,
  page_count: 2,
};

const VARIANT: ResumeSummary = {
  id: "resume-2",
  label: "Backend focus",
  kind: "VARIANT",
  filename: "cv-backend.pdf",
  content_hash: "hash-2",
  size_bytes: 2048,
  is_scanned: false,
  page_count: 1,
};

const TAILORED: ResumeSummary = {
  id: "resume-3",
  label: "Tailored for Example Labs",
  kind: "TAILORED",
  filename: "cv-tailored.pdf",
  content_hash: "hash-3",
  size_bytes: 1536,
  is_scanned: false,
  page_count: 2,
};

const RESUMES = [ORIGINAL, VARIANT, TAILORED];

/** Every tab the page opened, and the object URLs behind them. */
const opened: Array<{ url: string; target: string; features: string }> = [];
/** The blobs handed to `URL.createObjectURL`, in order. */
const created: Blob[] = [];
/** The object URLs revoked again. */
const revoked: string[] = [];

/**
 * The tab `window.open` handed back, with the listeners parked on it.
 *
 * The page revokes a blob URL when the tab that opened it reports
 * `load`, so the stub has to accept that listener and the test has to
 * be able to fire it - otherwise the revoke never happens and the
 * assertion below would pass for the wrong reason.
 */
const lastTab: { load: Array<() => void> } = { load: [] };

/** One upload the page sent, as the scripted XHR recorded it. */
interface SentUpload {
  readonly method: string;
  readonly url: string;
  readonly headers: Record<string, string>;
  /** The multipart `file` field's name, which is the whole question. */
  readonly filename: string | null;
}

const sentUploads: SentUpload[] = [];

/**
 * A scripted `XMLHttpRequest`.
 *
 * A replace uploads a document, so it goes out as an
 * `XMLHttpRequest` - the one transport that reports upload progress.
 * MSW's node server patches Node's own XHR surface, not the one jsdom
 * installs, so an upload in a unit test never reaches the mock server:
 * it dials a port nothing listens on and stalls (`tests/setup.ts` is
 * the place that boundary is written down). This double records what
 * the page sent and forwards the upload to the mock server through the
 * transport MSW does intercept, so a test still steers the answer with
 * the same `server.use(http.put(...))` it uses everywhere else.
 */
class ScriptedXhr {
  static readonly UNSENT = 0;
  static readonly OPENED = 1;
  static readonly HEADERS_RECEIVED = 2;
  static readonly LOADING = 3;
  static readonly DONE = 4;

  readonly upload = { onprogress: null as ((event: ProgressEvent) => void) | null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  status = 0;
  responseText = "";

  private method = "";
  private url = "";
  private headers: Record<string, string> = {};
  private answered = false;

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(name: string, value: string): void {
    this.headers[name] = value;
  }

  send(body: unknown): void {
    if (this.answered) return;
    this.answered = true;
    const form = body instanceof FormData ? body : null;
    const file = form?.get("file");
    sentUploads.push({
      method: this.method,
      url: this.url,
      headers: { ...this.headers },
      filename: file instanceof File ? file.name : null,
    });
    // Progress first, as a browser reports it while the body is going
    // out: the dialog shows a real percentage because of this.
    this.upload.onprogress?.({
      type: "progress",
      lengthComputable: true,
      loaded: 50,
      total: 100,
    } as ProgressEvent);
    void fetch(this.url, {
      method: this.method,
      headers: this.headers,
      body: body as BodyInit,
    })
      .then(async (response) => {
        this.status = response.status;
        this.responseText = await response.text();
        this.onload?.();
      })
      .catch(() => {
        this.onerror?.();
      });
  }

  abort(): void {
    this.onabort?.();
  }
}

beforeEach(() => {
  opened.length = 0;
  created.length = 0;
  revoked.length = 0;
  sentUploads.length = 0;
  lastTab.load.length = 0;
  vi.stubGlobal("XMLHttpRequest", ScriptedXhr);
  // jsdom implements neither object-URL factory, and the page guards on
  // exactly that absence - so these stand in for the browser rather
  // than for the page. A test that forgot them would see the "cannot
  // open" notice instead of a silent pass.
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    writable: true,
    value: (blob: Blob) => {
      created.push(blob);
      return `blob:resume-${created.length}`;
    },
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    configurable: true,
    writable: true,
    value: (url: string) => {
      revoked.push(url);
    },
  });
  vi.spyOn(window, "open").mockImplementation((url?, target?, features?) => {
    opened.push({ url: String(url), target: String(target), features: String(features) });
    return {
      addEventListener: (type: string, listener: () => void) => {
        if (type === "load") {
          lastTab.load.push(listener);
        }
      },
    } as unknown as Window;
  });
});

afterEach(() => {
  Reflect.deleteProperty(URL, "createObjectURL");
  Reflect.deleteProperty(URL, "revokeObjectURL");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/**
 * The Resumes page, settled, over a list the test controls.
 *
 * A handler registered *after* this is the one in force when a write's
 * invalidation reads the list again - MSW gives the first handler of
 * the most recent `use` call precedence - which is how a test proves
 * the page re-read rather than trusting what it remembered.
 */
async function openResumes(
  items: ResumeSummary[] = RESUMES,
): Promise<Array<{ resume: ResumeSummary; row: HTMLElement }>> {
  server.use(http.get("/api/resumes", () => HttpResponse.json(items)));
  renderAt("/resumes");
  await waitForRoute("Resumes");
  return items.map((resume) => ({
    resume,
    row: screen.getByText(resume.label).closest("li") as HTMLElement,
  }));
}

/** The row of one kind, so a test never guesses which row it is on. */
function rowOf(
  rows: Array<{ resume: ResumeSummary; row: HTMLElement }>,
  kind: string,
): HTMLElement {
  const found = rows.find((entry) => entry.resume.kind === kind);
  if (!found) throw new Error(`no ${kind} row in the fixture list`);
  return found.row;
}

/**
 * The page-level notice, which is where an action reports its result.
 *
 * The wait is given the same room `waitForRoute` is given: a notice
 * arrives after a write, its invalidation and a re-read, and a timeout
 * here would be a flaky test rather than a real failure.
 */
async function pageNotice(text: string | RegExp): Promise<HTMLElement> {
  const node = await screen.findByText(text, undefined, { timeout: 5_000 });
  expect(node.closest("[role='status']")).not.toBeNull();
  return node;
}

/** The file the candidate picks in the replace dialog. */
function replacementFile(name = "replacement.pdf"): File {
  return new File(["%PDF-1.4 replacement"], name, { type: "application/pdf" });
}

/** Open the replace dialog on a row and choose a file in it. */
async function openReplace(
  user: ReturnType<typeof userEvent.setup>,
  row: HTMLElement,
  file: File | null = replacementFile(),
) {
  await user.click(within(row).getByRole("button", { name: /replace file/i }));
  const dialog = await screen.findByRole("dialog");
  const input = within(dialog).getByLabelText(/new file/i);
  if (file) await user.upload(input, file);
  return { dialog, input };
}

describe("resume management controls", () => {
  it("offers view, replace and delete on a resume the candidate uploaded", async () => {
    const rows = await openResumes();

    for (const kind of ["ORIGINAL", "VARIANT"]) {
      const row = rowOf(rows, kind);
      expect(
        within(row).getByRole("button", { name: /view rendered pdf/i }),
      ).toBeInTheDocument();
      for (const name of [/view uploaded file/i, /replace file/i, /^delete$/i]) {
        expect(within(row).getByRole("button", { name })).toBeEnabled();
      }
    }
  });

  it("opens the stored file rather than the agent's rendering", async () => {
    const rows = await openResumes();
    const fileRequests: string[] = [];
    server.use(
      http.get("/api/resumes/:resumeId/file", ({ request }) => {
        fileRequests.push(new URL(request.url).pathname);
        // The bytes the store holds, with the content type the
        // contract gives them: the page hands the body straight to an
        // object URL and never reads it.
        return new HttpResponse(
          new Blob(["%PDF-1.4 stored"], { type: "application/pdf" }),
          {
            headers: {
              "content-type": "application/pdf",
              "content-disposition": "inline",
            },
          },
        );
      }),
    );
    const user = userEvent.setup();

    await user.click(
      within(rowOf(rows, "ORIGINAL")).getByRole("button", {
        name: /view uploaded file/i,
      }),
    );

    await waitFor(() => expect(fileRequests).toEqual(["/api/resumes/resume-1/file"]));
    // The bytes are opened, not parsed: the blob reaches the object URL
    // exactly as it came off the wire. The type and size are the
    // assertions, not `instanceof Blob` - the body is built by Node's
    // own implementation inside MSW, and a cross-realm `instanceof` is
    // false for the very object the page handed over.
    expect(created).toHaveLength(1);
    expect(created[0]?.type).toBe("application/pdf");
    expect(created[0]?.size).toBeGreaterThan(0);
    // A new tab, no opener, and nothing revoked while the tab is still
    // loading: the URL has to outlive `window.open` for the tab to fetch
    // it, so revoking here would hand the candidate a blank window.
    expect(opened).toEqual([
      { url: "blob:resume-1", target: "_blank", features: "noopener,noreferrer" },
    ]);
    expect(revoked).toEqual([]);
    // The document is read once and freed once: the revoke lands when
    // the tab says it has the bytes, and never before.
    act(() => {
      for (const listener of lastTab.load) {
        listener();
      }
    });
    expect(revoked).toEqual(["blob:resume-1"]);
  });

  it("says so when the browser blocks the preview window", async () => {
    const rows = await openResumes();
    server.use(
      http.get(
        "/api/resumes/:resumeId/file",
        () =>
          new HttpResponse(new Blob(["%PDF-1.4 stored"], { type: "application/pdf" }), {
            headers: { "content-type": "application/pdf" },
          }),
      ),
    );
    vi.spyOn(window, "open").mockReturnValue(null);
    const user = userEvent.setup();

    await user.click(
      within(rowOf(rows, "ORIGINAL")).getByRole("button", {
        name: /view uploaded file/i,
      }),
    );

    await pageNotice("Your browser blocked the preview window for this file.");
    // The URL is freed immediately: there is no tab left to read it.
    expect(created).toHaveLength(1);
    expect(revoked).toEqual(["blob:resume-1"]);
  });

  it("reports why the stored file could not be opened", async () => {
    const rows = await openResumes();
    server.use(
      http.get("/api/resumes/:resumeId/file", () =>
        problem(404, "not_found", "No resume with id resume-2 belongs to you."),
      ),
    );
    const user = userEvent.setup();

    await user.click(
      within(rowOf(rows, "VARIANT")).getByRole("button", { name: /view uploaded file/i }),
    );

    await pageNotice(
      "The stored file could not be opened: No resume with id resume-2 belongs to you.",
    );
    // Nothing was opened: a refusal is not a document.
    expect(opened).toEqual([]);
    expect(created).toEqual([]);
  });

  it("explains that a tailored resume has no upload to replace, but can be deleted", async () => {
    const rows = await openResumes();
    const row = rowOf(rows, "TAILORED");

    // Replace is present and unavailable rather than missing, and the
    // sentence beside it says why. Delete stays available: a tailored
    // resume is a derivation, and deleting it is what frees the
    // original to be replaced or deleted in turn.
    expect(within(row).getByRole("button", { name: /replace file/i })).toBeDisabled();
    expect(within(row).getByRole("button", { name: /^delete$/i })).toBeEnabled();
    expect(
      within(row).getByText(
        /a tailored resume is generated from your original for one application/i,
      ),
    ).toBeInTheDocument();
    // Reading it is still allowed: it is a real stored document.
    expect(
      within(row).getByRole("button", { name: /view uploaded file/i }),
    ).toBeEnabled();
  });
});

describe("resume deletion", () => {
  it("asks before deleting, and deletes nothing when the question is answered no", async () => {
    const deletes: string[] = [];
    server.use(
      http.delete("/api/resumes/:resumeId", ({ request }) => {
        deletes.push(new URL(request.url).pathname);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const rows = await openResumes();
    let reads = 0;
    server.use(
      http.get("/api/resumes", () => {
        reads += 1;
        return HttpResponse.json(RESUMES);
      }),
    );
    const user = userEvent.setup();

    await user.click(
      within(rowOf(rows, "VARIANT")).getByRole("button", { name: /^delete$/i }),
    );

    // The confirmation names the resume, what has to be deleted first
    // and that this cannot be undone - before anything is sent.
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete “Backend focus”?")).toBeInTheDocument();
    expect(
      within(dialog).getByText(/any version made from it has to be deleted first/i),
    ).toBeInTheDocument();
    expect(within(dialog).getByText(/this cannot be undone/i)).toBeInTheDocument();
    expect(deletes).toEqual([]);

    await user.click(within(dialog).getByRole("button", { name: /keep resume/i }));

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(deletes).toEqual([]);
    // The row is still there, and the list was not read back: a
    // cancelled question changes nothing.
    expect(screen.getByText("Backend focus")).toBeInTheDocument();
    expect(reads).toBe(0);
  });

  it("deletes on confirm, re-reads the list and says so", async () => {
    const deletes: string[] = [];
    server.use(
      http.delete("/api/resumes/:resumeId", ({ request }) => {
        deletes.push(new URL(request.url).pathname);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const rows = await openResumes();
    let reads = 0;
    server.use(
      http.get("/api/resumes", () => {
        reads += 1;
        // The read after the write is what the server now holds: the
        // resume is gone from it.
        return HttpResponse.json([ORIGINAL, TAILORED]);
      }),
    );
    const user = userEvent.setup();

    await user.click(
      within(rowOf(rows, "VARIANT")).getByRole("button", { name: /^delete$/i }),
    );
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /delete resume/i }));

    await waitFor(() => expect(deletes).toEqual(["/api/resumes/resume-2"]));
    // Straight quotes, the same ones the page writes the notice with:
    // only the dialog's own copy uses the typographic pair.
    await pageNotice('Deleted "Backend focus".');
    // The invalidated list is read again rather than trusted to
    // remember itself, so the deleted row actually leaves the page.
    await waitFor(() => expect(reads).toBeGreaterThan(0));
    await waitFor(() =>
      expect(screen.queryByText("Backend focus")).not.toBeInTheDocument(),
    );
  });

  it("surfaces the refusal's own detail when derived versions are in the way", async () => {
    const deletes: string[] = [];
    server.use(
      http.delete("/api/resumes/:resumeId", ({ request }) => {
        deletes.push(new URL(request.url).pathname);
        return problem(
          409,
          "permanent",
          "Resume resume-2 has versions made from it. Delete those first.",
        );
      }),
    );
    const rows = await openResumes();
    const user = userEvent.setup();

    await user.click(
      within(rowOf(rows, "VARIANT")).getByRole("button", { name: /^delete$/i }),
    );
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /delete resume/i }));

    // The backend's instruction, not a generic failure: the candidate
    // needs to know which step comes first.
    await pageNotice(
      "The resume was not deleted: Resume resume-2 has versions made from it. Delete those first.",
    );
    // Nothing was removed, and the write was attempted once.
    expect(screen.getByText("Backend focus")).toBeInTheDocument();
    expect(deletes).toEqual(["/api/resumes/resume-2"]);
  });
});

describe("resume replacement", () => {
  it("replaces the stored file through the dialog and names it", async () => {
    const puts: Array<{ path: string; method: string }> = [];
    server.use(
      http.put("/api/resumes/:resumeId", ({ request }) => {
        puts.push({ path: new URL(request.url).pathname, method: request.method });
        return HttpResponse.json({
          ...VARIANT,
          filename: "replacement.pdf",
          warnings: ["no text layer detected; OCR is not applied"],
          already_stored: false,
        });
      }),
    );
    const rows = await openResumes();
    const user = userEvent.setup();
    const { dialog, input } = await openReplace(user, rowOf(rows, "VARIANT"));

    // While there is nothing to refuse, the control is described by the
    // hint about what a stored file may be.
    const describedBy = input.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toHaveTextContent(
      /pdf, doc or docx/i,
    );

    await user.click(within(dialog).getByRole("button", { name: /replace file/i }));

    // A multipart PUT to the resume itself, answered with the stored
    // summary, and the announcement names what is stored now.
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({ path: "/api/resumes/resume-2", method: "PUT" });
    // The file travelled in the field the contract names, and the
    // upload carried the token-aware headers every call this client
    // makes carries.
    expect(sentUploads).toHaveLength(1);
    expect(sentUploads[0]?.filename).toBe("replacement.pdf");
    expect(sentUploads[0]?.headers["X-API-Token"]).toBeUndefined();
    expect(sentUploads[0]?.headers["Accept"]).toBe("application/json");
    // The parser's notes travel with the summary, so a file with no text
    // layer says so rather than looking like a clean replacement.
    await pageNotice(
      'Replaced "replacement.pdf". no text layer detected; OCR is not applied',
    );
    // The dialog closes behind the announcement rather than sitting
    // open over a finished action.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("says when the bytes it was given were already the stored ones", async () => {
    server.use(
      http.put("/api/resumes/:resumeId", () =>
        HttpResponse.json({
          ...VARIANT,
          filename: "already-there.pdf",
          warnings: [],
          already_stored: true,
        }),
      ),
    );
    const rows = await openResumes();
    const user = userEvent.setup();
    const { dialog } = await openReplace(user, rowOf(rows, "VARIANT"));

    await user.click(within(dialog).getByRole("button", { name: /replace file/i }));

    // Nothing new was stored, and the candidate is told that rather than
    // being shown a success that changed nothing.
    await pageNotice('Replaced "already-there.pdf". Those bytes were already stored.');
  });

  it("refuses to send a replace with no file chosen", async () => {
    const puts: string[] = [];
    server.use(
      http.put("/api/resumes/:resumeId", ({ request }) => {
        puts.push(new URL(request.url).pathname);
        return HttpResponse.json(VARIANT);
      }),
    );
    const rows = await openResumes();
    const user = userEvent.setup();
    const { dialog } = await openReplace(user, rowOf(rows, "VARIANT"), null);

    await user.click(within(dialog).getByRole("button", { name: /replace file/i }));

    // Checked here rather than sent: an empty upload is a round-trip
    // the backend would refuse with a 422, and the message belongs
    // beside the control it is about.
    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent(/choose the file to store in its place/i);
    const input = within(dialog).getByLabelText(/new file/i);
    expect(input).toHaveAttribute("aria-invalid", "true");
    const describedBy = input.getAttribute("aria-describedby");
    expect(document.getElementById(describedBy as string)).toBe(alert);
    expect(puts).toEqual([]);
    expect(sentUploads).toEqual([]);
  });

  const REFUSALS = [
    { status: 409, detail: "This resume has versions made from it. Delete those first." },
    { status: 413, detail: "The file is larger than the upload size limit." },
    { status: 422, detail: "Only PDF, DOC and DOCX files can be stored." },
  ];

  it.each(REFUSALS)(
    "reads the $status refusal as the instruction it is",
    async ({ status, detail }) => {
      const puts: string[] = [];
      server.use(
        http.put("/api/resumes/:resumeId", ({ request }) => {
          puts.push(new URL(request.url).pathname);
          return problem(status, "permanent", detail);
        }),
      );
      const rows = await openResumes();
      const user = userEvent.setup();
      const { dialog, input } = await openReplace(user, rowOf(rows, "VARIANT"));

      await user.click(within(dialog).getByRole("button", { name: /replace file/i }));

      // The dialog stays open over the refused file, so the message is
      // the one the input describes...
      const alert = await within(dialog).findByRole("alert");
      expect(alert).toHaveTextContent(detail);
      const describedBy = input.getAttribute("aria-describedby");
      expect(document.getElementById(describedBy as string)).toBe(alert);
      expect(input).toHaveAttribute("aria-invalid", "true");
      // ...and the page notice carries the same words, which is where
      // a 409's "delete the derived versions first" is acted on.
      await pageNotice(`The file was not replaced: ${detail}`);
      expect(puts).toEqual(["/api/resumes/resume-2"]);
    },
  );
});
