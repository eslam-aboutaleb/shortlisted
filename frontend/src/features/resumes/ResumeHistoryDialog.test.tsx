import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { renderAt, waitForRoute } from "@/test/render";
import { server } from "@/test/server";

it("reads real history on demand and distinguishes selectable documents from tailoring records", async () => {
  const readIds: string[] = [];
  server.use(
    http.get("*/api/resumes", () =>
      HttpResponse.json([
        {
          id: "owned-resume",
          label: "Candidate CV",
          filename: "cv.pdf",
          kind: "ORIGINAL",
          content_hash: "hash",
          size_bytes: 120,
          is_scanned: false,
          page_count: 1,
        },
      ]),
    ),
    http.get("*/api/resumes/:id/versions", ({ params }) => {
      readIds.push(String(params.id));
      return HttpResponse.json([
        {
          id: "doc",
          resume_id: "owned-resume",
          entry_type: "document",
          label: "Backend focus",
          kind: "VARIANT",
          selectable: true,
          artifact_available: true,
          created_at: null,
          parent_resume_id: "owned-resume",
          parent_version_id: null,
          version_number: null,
        },
        {
          id: "receipt",
          resume_id: "owned-resume",
          entry_type: "tailoring_version",
          label: "Tailoring version 2",
          kind: "TAILORING_RECEIPT",
          selectable: false,
          artifact_available: false,
          created_at: null,
          parent_resume_id: "owned-resume",
          parent_version_id: "previous",
          version_number: 2,
        },
      ]);
    }),
  );
  renderAt("/resumes");
  await waitForRoute("Resumes");
  expect(readIds).toEqual([]);
  await userEvent.setup().click(
    await screen.findByRole("button", {
      name: "View version history for Candidate CV",
    }),
  );
  const list = await screen.findByRole("list", { name: "Resume versions" });
  expect(await within(list).findByText("Backend focus")).toBeVisible();
  expect(within(list).getByText("CV document · File available")).toBeVisible();
  expect(within(list).getByText("Tailoring record · File unavailable")).toBeVisible();
  expect(readIds).toEqual(["owned-resume"]);
});
