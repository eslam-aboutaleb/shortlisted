/**
 * The dashboard's greeting (spec §39).
 *
 * The hour is a parameter rather than a hidden `Date.now()`, for the
 * same reason the rest of the backend injects its clock: a greeting
 * that cannot be pinned is a greeting a test can only assert with a
 * range, and a range is what makes "Good afternoon at 00:30" pass.
 *
 * The boundaries are stated rather than tuned: morning up to noon,
 * afternoon to six, evening after. Midnight belongs to the evening,
 * because "Good evening" is the honest thing to say at the start of a
 * day nobody has greeted yet, and "Good morning" at 00:30 is not.
 */

/**
 * `Good morning`, `Good afternoon` or `Good evening` for an hour (0–23).
 *
 * The first five hours belong to the evening rather than the morning:
 * "Good morning" at 02:00 is not a greeting, it is a mistake, and a
 * candidate who is up at two in the morning is being greeted for the
 * night they have not finished.
 */
export function greetingFor(hour: number): string {
  const normalised = ((Math.trunc(hour) % 24) + 24) % 24;
  if (normalised >= 5 && normalised < 12) return "Good morning";
  if (normalised >= 12 && normalised < 18) return "Good afternoon";
  return "Good evening";
}

/** The greeting for a moment in time. */
export function greetingAt(now: Date): string {
  return greetingFor(now.getHours());
}
