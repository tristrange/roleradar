/**
 * M07B task 11 — deterministic evidence suggestions (pure functions).
 *
 * `suggestFactIds` proposes which career-profile facts an application draft
 * could draw on, using ONLY explicit phrase evidence:
 *
 * - The single permissible role-evidence field for matching is
 *   `RoleContext.title`. Employer labels, work mode, eligibility, availability
 *   and occurrence source names/URLs are display context and are NEVER matched
 *   (no employer-derived matches, no URL scraping).
 * - Profile phrases are owner-authored only: experience roles, experience
 *   skill entries, education credentials and skill names.
 * - Matching is case-insensitive exact-phrase with word boundaries
 *   (`[a-z0-9]` is a word character), so "Net" never matches "Internet" and
 *   "R" never matches "Engineer". Single-character phrases (such as "R" or
 *   "C") and punctuation-only phrases are skipped as too ambiguous, while
 *   distinctive phrases with non-alphanumeric edges ("C++", "C#") still
 *   match. Multi-word phrases must match in full.
 * - The result is a list of existing stable fact IDs in a fixed order
 *   (experience, then education, then skills; profile order within each
 *   group), deduplicated. No text is invented and no score is claimed: the
 *   UI labels these as "suggested", and the owner always selects explicitly.
 * - When the role evidence is sparse (no title, or no exact phrase matches)
 *   the result is empty and the UI directs the owner to manual selection.
 *
 * All inputs are read projections held in memory only; nothing here persists
 * provider data.
 */

import type { CareerProfile, RoleContext } from "../contracts";

/** Collapse whitespace, trim and lowercase for comparison. */
function normalizePhrase(raw: string): string {
  return raw.trim().replace(/\s+/g, " ").toLowerCase();
}

function countAlphanumeric(value: string): number {
  return (value.match(/[a-z0-9]/g) ?? []).length;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * True when `phrase` appears in `normalizedTitle` as an exact phrase bounded
 * by non-word characters (or string edges). Both inputs are already
 * normalized lowercase. Single-character and punctuation-only phrases never
 * match (documented ambiguity guard).
 */
export function phraseMatchesTitle(phrase: string, normalizedTitle: string): boolean {
  const normalized = normalizePhrase(phrase);
  if (normalized.length < 2 || countAlphanumeric(normalized) === 0) return false;
  if (normalizedTitle.length === 0) return false;
  const pattern = new RegExp(`(?<![a-z0-9])${escapeRegExp(normalized)}(?![a-z0-9])`);
  return pattern.test(normalizedTitle);
}

/**
 * Suggest selectable fact IDs from the profile for the current target, based
 * only on explicit evidence in the role title. Returns fact IDs, never
 * invented text, and never a score. Empty when the role context or title is
 * missing, or when no exact phrase matches — manual selection is then the
 * intended path.
 */
export function suggestFactIds(
  profile: CareerProfile,
  roleContext: RoleContext | null,
): string[] {
  const title = roleContext?.title;
  if (!title || title.trim().length === 0) return [];
  const normalizedTitle = normalizePhrase(title);

  const ids: string[] = [];
  const seen = new Set<string>();
  const push = (factId: string): void => {
    if (!seen.has(factId)) {
      seen.add(factId);
      ids.push(factId);
    }
  };

  for (const fact of profile.experience) {
    const phrases = [fact.role, ...fact.skills];
    if (phrases.some((phrase) => phraseMatchesTitle(phrase, normalizedTitle))) {
      push(fact.fact_id);
    }
  }
  for (const fact of profile.education) {
    if (fact.credential && phraseMatchesTitle(fact.credential, normalizedTitle)) {
      push(fact.fact_id);
    }
  }
  for (const fact of profile.skills) {
    if (phraseMatchesTitle(fact.name, normalizedTitle)) {
      push(fact.fact_id);
    }
  }
  return ids;
}
