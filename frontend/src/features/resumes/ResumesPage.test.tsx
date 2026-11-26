/**
 * The Resumes page's version controls (spec §73).
 *
 * The page's own client-side refusal ("Name the version") was a
 * paragraph beside the input rather than a message tied to it, and a
 * 422 that named the `label` field was not read at all. Both are the
 * same failure: a screen reader reaches the input, hears nothing about
 * the error, and a sighted user has to work out which words belong to
 * which box.
 *
 * What is pinned here is the association — `aria-describedby` resolving
 * to the message that is about the input it is on — for both the
 * client check and the API's own 422.
 */

import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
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
  filename: "backend.pdf",
  content_hash: "hash-2",
  size_bytes: 2048,
  is_scanned: false,
  page_count: 1,
};

/** The original row, the only source from which the API permits a variant. */
async function openResumes() {
  server.use(http.get("/api/resumes", () => HttpResponse.json([ORIGINAL, VARIANT])));
  renderAt("/resumes");
  await waitForRoute("Resumes");
  const row = (await screen.findByText("Original CV")).closest("li")!;
  return {
    row,
    input: within(row).getByRole("textbox", { name: /new version name/i }),
  };
}

describe("resumes page version controls", () => {
  it("lists the resumes with their kinds", async () => {
    await openResumes();

    const original = screen.getByText("Original CV").closest("li")!;
    expect(within(original).getByText(/your original upload/i)).toBeInTheDocument();
    expect(screen.getByText("Backend focus").closest("li")!).toBeInTheDocument();
  });

  it("ties the empty-name refusal to the input it is about", async () => {
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([ORIGINAL, VARIANT])),
      http.post("/api/resumes/:id/versions", () => HttpResponse.json(VARIANT)),
    );
    const user = userEvent.setup();
    const { row, input } = await openResumes();

    await user.click(within(row).getByRole("button", { name: /create version/i }));

    const message = await within(row).findByRole("alert");
    expect(message).toHaveTextContent(/name the version/i);
    // The input is marked invalid, and the message is the one the
    // input describes: a refusal read aloud only while the field is
    // focused, which is how every other control on this page reports.
    expect(input).toHaveAttribute("aria-invalid", "true");
    const describedBy = input.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toBe(message);
  });

  it("binds a 422 that names the field to the input it is about", async () => {
    // `ApiProblem` parses the 422's `errors[]`; a message that names the
    // `label` field has to land beside that field rather than nowhere.
    server.use(
      http.get("/api/resumes", () => HttpResponse.json([ORIGINAL, VARIANT])),
      http.post("/api/resumes/:id/versions", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Version refused",
            status: 422,
            code: "validation_failed",
            detail: "one field was refused",
            errors: [
              { field: "label", message: "A version by that name already exists." },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    const user = userEvent.setup();
    const { row, input } = await openResumes();

    await user.type(input, "Payments focus");
    await user.click(within(row).getByRole("button", { name: /create version/i }));

    await waitFor(() => expect(input).toHaveAttribute("aria-invalid", "true"));
    const describedBy = input.getAttribute("aria-describedby");
    expect(describedBy as string).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toHaveTextContent(
      /a version by that name already exists/i,
    );
  });
});

it("only offers variant creation from an original CV, matching the existing API rule", async () => {
  server.use(http.get("/api/resumes", () => HttpResponse.json([ORIGINAL, VARIANT])));
  renderAt("/resumes");
  await waitForRoute("Resumes");
  const original = (await screen.findByText("Original CV")).closest("li")!;
  const variant = screen.getByText("Backend focus").closest("li")!;
  expect(
    within(original).getByRole("textbox", { name: /new version name/i }),
  ).toBeVisible();
  expect(
    within(variant).queryByRole("textbox", { name: /new version name/i }),
  ).not.toBeInTheDocument();
});
