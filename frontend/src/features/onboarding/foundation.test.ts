/**
 * Onboarding wizard: foundation tests.
 *
 * Covers the pure logic the UI builds on — per-step validation,
 * draft persistence and restoration, and the seed data (alias
 * generation, indicative FX conversion) — before the components
 * that render it.
 */

import { beforeEach, describe, expect, it } from "vitest";

import { clearDraft, hasDraft, loadDraft, saveDraft } from "./draft";
import { generateRoleAliases, indicativeUsdPreview, parseWholeNumber } from "./seed";
import { validateStep } from "./validation";
import { DEFAULT_DRAFT, type OnboardingDraft, type WizardStep } from "./types";

function draftWith(patch: Partial<OnboardingDraft>): OnboardingDraft {
  return { ...DEFAULT_DRAFT, ...patch };
}

beforeEach(() => {
  window.sessionStorage.clear();
});

describe("validation", () => {
  it("requires a CV on step 1", () => {
    const errors = validateStep(1, DEFAULT_DRAFT);
    expect(errors.resume).toBeDefined();
  });

  it("passes step 1 once a resume is uploaded", () => {
    const errors = validateStep(1, draftWith({ resumeId: "resume-1" }));
    expect(errors).toEqual({});
  });

  it("requires at least one target role on step 2", () => {
    const errors = validateStep(2, DEFAULT_DRAFT);
    expect(errors.roles).toBeDefined();
  });

  it("rejects a blank target role", () => {
    const errors = validateStep(2, draftWith({ includedRoles: ["Engineer", "  "] }));
    expect(errors["role-1"]).toBeDefined();
  });

  it("rejects a blank alias or label", () => {
    const errors = validateStep(
      2,
      draftWith({
        includedRoles: ["Engineer"],
        roleAliases: { "": "Engineer" },
      }),
    );
    expect(errors.roleAliases).toBeDefined();
  });

  it("requires a location unless the scope is global", () => {
    const errors = validateStep(3, draftWith({ remoteScope: "country", locations: [] }));
    expect(errors.locations).toBeDefined();
  });

  it("allows no locations with a global scope", () => {
    const errors = validateStep(3, draftWith({ remoteScope: "global", locations: [] }));
    expect(errors).toEqual({});
  });

  it("rejects a blank location", () => {
    const errors = validateStep(3, draftWith({ locations: ["Cairo", ""] }));
    expect(errors["location-1"]).toBeDefined();
  });

  it("requires at least one salary expectation on step 4", () => {
    const errors = validateStep(4, DEFAULT_DRAFT);
    expect(errors.salary).toBeDefined();
  });

  it("rejects a non-numeric salary amount", () => {
    const errors = validateStep(
      4,
      draftWith({
        salaryEgp: { amount: "30,000", period: "MONTH" },
      }),
    );
    expect(errors["salary-egp"]).toBeDefined();
  });

  it("accepts a whole-number salary in either currency", () => {
    const errors = validateStep(
      4,
      draftWith({
        salaryEgp: { amount: "30000", period: "MONTH" },
      }),
    );
    expect(errors).toEqual({});
  });

  it("rejects a limit above its maximum on step 5", () => {
    const errors = validateStep(
      5,
      draftWith({ limits: { ...DEFAULT_DRAFT.limits, discover: "501" } }),
    );
    expect(errors["limit-discover"]).toBe("At most 500.");
  });

  it("rejects a non-integer limit", () => {
    const errors = validateStep(
      5,
      draftWith({ limits: { ...DEFAULT_DRAFT.limits, submit: "five" } }),
    );
    expect(errors["limit-submit"]).toBeDefined();
  });

  it("accepts in-range limits", () => {
    const errors = validateStep(5, DEFAULT_DRAFT);
    expect(errors).toEqual({});
  });

  it("validates every step without throwing", () => {
    for (const step of [1, 2, 3, 4, 5] as WizardStep[]) {
      expect(() => validateStep(step, DEFAULT_DRAFT)).not.toThrow();
    }
  });
});

describe("draft persistence", () => {
  it("round-trips a draft through sessionStorage", () => {
    const draft = draftWith({
      resumeId: "resume-1",
      includedRoles: ["Engineer"],
      locations: ["Cairo"],
    });
    saveDraft(draft);
    expect(hasDraft()).toBe(true);
    expect(loadDraft()).toEqual(draft);
  });

  it("returns the default draft when nothing is stored", () => {
    expect(loadDraft()).toEqual(DEFAULT_DRAFT);
    expect(hasDraft()).toBe(false);
  });

  it("discards a corrupted draft instead of throwing", () => {
    window.sessionStorage.setItem("job-agent.onboarding.draft.v1", "{not json");
    expect(loadDraft()).toEqual(DEFAULT_DRAFT);
  });

  it("fills missing fields from the default draft", () => {
    window.sessionStorage.setItem(
      "job-agent.onboarding.draft.v1",
      JSON.stringify({ includedRoles: ["Engineer"] }),
    );
    const restored = loadDraft();
    expect(restored.includedRoles).toEqual(["Engineer"]);
    expect(restored.locations).toEqual([]);
    expect(restored.remoteScope).toBe("unknown");
  });

  it("rejects an unknown remote scope", () => {
    window.sessionStorage.setItem(
      "job-agent.onboarding.draft.v1",
      JSON.stringify({ remoteScope: "galaxy" }),
    );
    expect(loadDraft().remoteScope).toBe("unknown");
  });

  it("clears the draft", () => {
    saveDraft(DEFAULT_DRAFT);
    clearDraft();
    expect(hasDraft()).toBe(false);
  });
});

describe("seed data", () => {
  it("generates aliases for a known role", () => {
    expect(generateRoleAliases("Frontend Engineer")).toContain("frontend developer");
  });

  it("generates generic aliases for an unknown role", () => {
    const aliases = generateRoleAliases("Quantum Ethicist");
    expect(aliases.length).toBeGreaterThan(0);
    expect(aliases).toContain("quantum ethicist");
  });

  it("returns no aliases for a blank role", () => {
    expect(generateRoleAliases("   ")).toEqual([]);
  });

  it("parses whole numbers only", () => {
    expect(parseWholeNumber("42")).toBe(42);
    expect(parseWholeNumber(" 42 ")).toBe(42);
    expect(parseWholeNumber("-1")).toBeNull();
    expect(parseWholeNumber("3.5")).toBeNull();
    expect(parseWholeNumber("")).toBeNull();
  });

  it("converts EGP to USD at the indicative rate", () => {
    // 30,000 EGP/month = 360,000 EGP/year; at 48 EGP/USD that is
    // 7,500 USD/year.
    const preview = indicativeUsdPreview({ amount: "30000", period: "MONTH" }, "YEAR");
    expect(preview).toBe(7500);
  });

  it("converts across periods", () => {
    // 360,000 EGP/year -> 7,500 USD/year -> 625 USD/month.
    const preview = indicativeUsdPreview({ amount: "30000", period: "MONTH" }, "MONTH");
    expect(preview).toBe(625);
  });

  it("returns null when no EGP amount is set", () => {
    expect(indicativeUsdPreview({ amount: "", period: "MONTH" }, "YEAR")).toBeNull();
  });
});
