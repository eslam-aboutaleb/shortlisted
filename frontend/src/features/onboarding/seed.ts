/**
 * Static seed data for the onboarding wizard.
 *
 * Everything in this module is SEED DATA, and the UI says so wherever
 * it is shown:
 *  - role-alias suggestions are static until the role taxonomy lands
 *    in Session 6;
 *  - the EGP/USD rate is indicative until real FX providers land in
 *    Session 3, so every converted figure is labelled "indicative"
 *    and never presented as a live quote.
 */

import type { SalaryExpectation, SalaryPeriod } from "./types";

/** Canonical role -> static alias suggestions (seed data, Session 6). */
export const ROLE_ALIAS_SEEDS: Readonly<Record<string, readonly string[]>> = {
  "frontend engineer": [
    "frontend developer",
    "front-end engineer",
    "ui engineer",
    "client-side engineer",
  ],
  "backend engineer": [
    "backend developer",
    "server engineer",
    "api engineer",
    "platform engineer",
  ],
  "full-stack engineer": [
    "full stack developer",
    "fullstack engineer",
    "generalist engineer",
  ],
  "data engineer": ["data pipeline engineer", "etl engineer", "data platform engineer"],
  "machine learning engineer": [
    "ml engineer",
    "ai engineer",
    "mlops engineer",
    "applied scientist",
  ],
  "devops engineer": [
    "site reliability engineer",
    "sre",
    "infrastructure engineer",
    "cloud engineer",
  ],
  "product manager": ["pm", "product owner", "technical product manager"],
  designer: ["product designer", "ux designer", "ui designer"],
  "qa engineer": ["test engineer", "automation engineer", "sdet"],
  "mobile engineer": ["ios engineer", "android engineer", "mobile developer"],
};

/**
 * Alias suggestions for a role. Known roles resolve to the seed list;
 * anything else gets generic variants (engineer/developer swap,
 * lowercase). The result is always non-empty for a non-blank role.
 */
export function generateRoleAliases(role: string): string[] {
  const trimmed = role.trim();
  if (!trimmed) return [];
  const key = trimmed.toLowerCase();
  const seeded = ROLE_ALIAS_SEEDS[key];
  if (seeded) return [...seeded];

  const aliases = new Set<string>([key]);
  const lower = key.toLowerCase();
  if (lower.includes("engineer")) {
    aliases.add(lower.replaceAll("engineer", "developer"));
  }
  if (lower.includes("developer")) {
    aliases.add(lower.replaceAll("developer", "engineer"));
  }
  if (!lower.includes("engineer") && !lower.includes("developer")) {
    aliases.add(`${lower} engineer`);
    aliases.add(`${lower} developer`);
  }
  return [...aliases].slice(0, 4);
}

/**
 * Indicative EGP-per-USD rate. A static seed constant: the real FX
 * providers land in Session 3. Every figure derived from it must be
 * labelled "indicative".
 */
export const INDICATIVE_EGP_PER_USD = 48;

/** Approximate periods per year, mirroring the backend's cadence math. */
export const PERIODS_PER_YEAR: Readonly<Record<SalaryPeriod, number>> = {
  HOUR: 2080,
  DAY: 260,
  WEEK: 52,
  MONTH: 12,
  YEAR: 1,
};

/** A whole number of 0 or more, or null when the input is not one. */
export function parseWholeNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  return Number(trimmed);
}

/**
 * The EGP expectation expressed in USD at the given period, using the
 * indicative seed rate. Null when no EGP amount is set. The caller
 * always labels the result as an indicative conversion.
 */
export function indicativeUsdPreview(
  egp: SalaryExpectation,
  usdPeriod: SalaryPeriod,
): number | null {
  const amount = parseWholeNumber(egp.amount);
  if (amount === null) return null;
  const annualEgp = amount * PERIODS_PER_YEAR[egp.period];
  const annualUsd = annualEgp / INDICATIVE_EGP_PER_USD;
  return annualUsd / PERIODS_PER_YEAR[usdPeriod];
}

/** Formats a USD figure for the indicative preview, e.g. "$7,500". */
export function formatUsd(amount: number): string {
  const rounded = Math.round(amount);
  return `$${rounded.toLocaleString("en-US")}`;
}
