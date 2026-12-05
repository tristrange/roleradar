"""Shared workplace assessment (M06A.1, matcher corrected in M05A) — one
workplace verdict used by the local feed, the relevance geography dimension,
the discovery summary, the detail projection and the Careers Denmark read-side
check (``roleradar.live.geo`` reuses the same matcher), so all of them always
agree at one clock.

Field semantics are traced to the CONTRIBUTING occurrence (its source key via
the projection's per-field provenance), not guessed from the raw text:

- ``location_text`` is a supported workplace field only for provider kinds
  whose adapter mapping documents it as the provider-reported workplace
  location (``WORKPLACE_LOCATION_KINDS``). Jobicy, for example, maps its
  ``jobGeo`` candidate-geo field there — that is a candidate requirement, not
  a workplace.
- ``geography_text`` is a mixed field: several providers (Himalayas, WWR,
  Jobicy, Remote OK, Remotive) use it for candidate location restrictions or
  broad search regions, which supply NO local workplace. It counts as an
  ALTERNATE workplace only where the existing mapping establishes that
  meaning — a known ATS secondary location (Lever ``categories.allLocations``
  + country, Ashby ``secondaryLocations`` / postal address) — i.e. kinds in
  ``WORKPLACE_GEOGRAPHY_KINDS``. Without provenance (a bare field value with
  no contributing source) geography_text is unclear and never counts.
- Bare ``Remote`` / ``Worldwide`` / ``Anywhere`` / broad region wording is not
  a workplace: such texts leave the workplace unresolved rather than
  "outside area".

M05A place matcher (``place_verdict``): a supported workplace text is split
into alternative place components (``/`` ``;`` ``+`` newlines and the words
"or"/"eller"; commas stay inside a component because they carry address
hierarchy). Newlines are split BEFORE whitespace normalization, so a
newline-separated alternative list ("Copenhagen\nStockholm") keeps its
delimiter and is assessed as alternatives, not as one run-together phrase.
Each component is normalized (case, Unicode folding, whitespace, common dash
delimiters) and a configured municipality — or an explicitly supported
spelling of it — must match as a whole phrase on token edges, so a
street name ("Lyngbyvej"), a hyphenated compound ("Lyngby-vej"), a substring
in a different locality or a near/exclusion/broad qualifier ("near
Copenhagen", "Copenhagen area") cannot qualify. A component that also names
an explicit non-Denmark geography ("New Copenhagen, Alaska") cannot qualify
either; within one component, a later comma segment naming a non-Denmark
geography also taints a whole place-name match in an earlier segment
("Copenhagen, Sweden" is Copenhagen in Sweden, not the configured Danish
Copenhagen) — unless the configured municipality is itself a known foreign
locality, so a legitimately configured foreign municipality still qualifies
("Berlin, Germany" under ``area=["Berlin"]``). Danish district suffixes
("København K") and multi-location alternatives ("Copenhagen / Stockholm",
ATS alternates like "Stockholm, København Ø, SE") are preserved. Without a
qualifying component, supported place evidence that establishes a locality
outside the configured area is "outside_area"; broad regions, bare remote
wording, near/exclusion-only and otherwise ambiguous text stay "unresolved".

Workplace geography, work mode and remote (Denmark) eligibility stay separate
facts: a Danish workplace is never read as remote eligibility, and remote
eligibility is classified only from explicit restriction evidence
(``roleradar.catalog.geo.classify_eligibility``).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from roleradar.config import SourceConfig

__all__ = [
    "NON_DENMARK_TOKENS",
    "WORKPLACE_GEOGRAPHY_KINDS",
    "WORKPLACE_LOCATION_KINDS",
    "PlaceVerdict",
    "Verdict",
    "WorkplaceAssessment",
    "assess_workplace",
    "explicit_non_denmark_geography",
    "place_verdict",
    "workplace_sources_from_config",
]

# Provider adapter kinds whose `location_text` mapping is a provider-reported
# workplace location (Lever categories.location, Ashby job.location,
# Freehire row.location, Arbeitnow row.location, Jobdanmark address,
# Careers Denmark location).
WORKPLACE_LOCATION_KINDS = frozenset(
    {"lever", "ashby", "freehire", "arbeitnow", "jobdanmark", "careersdenmark"}
)
# Provider adapter kinds whose `geography_text` mapping is an ESTABLISHED
# alternate workplace (a known ATS secondary location), not a candidate
# restriction or broad search region.
WORKPLACE_GEOGRAPHY_KINDS = frozenset({"lever", "ashby"})

# Wording that names no workplace at all (bare remote / broad region tokens).
# Matched on the folded text, so the tokens are folded the same way.
_NON_WORKPLACE_TOKENS = (
    "remote",
    "worldwide",
    "anywhere",
    "global",
    "work from home",
    "wfh",
    "europe",
    "emea",
    "eea",
    "eu",
    "hovedstaden",
    "sjælland",
    "zealand",
    "scandinavia",
    "nordics",
    "fyn",
    "jylland",
    "jutland",
)
# Explicit non-Denmark geography tokens (English + Danish names, major cities
# outside Denmark and the US states), matched on word boundaries so e.g.
# "Polen" inside a longer Danish word or "uk" inside "Duke" never matches.
# Deliberately conservative: anything not listed here is unresolved, not a
# mismatch. Shared with the live read-side check (roleradar.live.geo).
NON_DENMARK_TOKENS = (
    "sweden",
    "sverige",
    "norway",
    "norge",
    "finland",
    "germany",
    "tyskland",
    "poland",
    "polen",
    "france",
    "frankrig",
    "spain",
    "spanien",
    "italy",
    "italien",
    "netherlands",
    "holland",
    "belgium",
    "belgien",
    "austria",
    "østrig",
    "switzerland",
    "schweiz",
    "united kingdom",
    "great britain",
    "england",
    "scotland",
    "wales",
    "ireland",
    "estonia",
    "estland",
    "latvia",
    "lettland",
    "lithuania",
    "litauen",
    "czech republic",
    "tjekkiet",
    "hungary",
    "ungarn",
    "romania",
    "rumænien",
    "bulgaria",
    "bulgarien",
    "greece",
    "grækenland",
    "portugal",
    "croatia",
    "kroatien",
    "serbia",
    "ukraine",
    "usa",
    "u.s.",
    "united states",
    "canada",
    "australia",
    "new zealand",
    "india",
    "china",
    "japan",
    "singapore",
    "uk",
    "stockholm",
    "oslo",
    "helsinki",
    "berlin",
    "hamburg",
    "münchen",
    "warsaw",
    "warszawa",
    "krakow",
    "prague",
    "praha",
    "vienna",
    "wien",
    "amsterdam",
    "rotterdam",
    "brussels",
    "bruxelles",
    "zurich",
    "zürich",
    "geneva",
    "london",
    "paris",
    "madrid",
    "barcelona",
    "milan",
    "rome",
    "dublin",
    "lisbon",
    "athens",
    "athen",
    "zagreb",
    "belgrade",
    "bucharest",
    "sofia",
    "toronto",
    "vancouver",
    "new york",
    "san francisco",
    "boston",
    "seattle",
    "austin",
    # US states (word-boundary matched, so "New Copenhagen, Alaska" is an
    # explicit non-Denmark locality).
    "alabama",
    "alaska",
    "arizona",
    "arkansas",
    "california",
    "colorado",
    "connecticut",
    "delaware",
    "florida",
    "georgia",
    "hawaii",
    "idaho",
    "illinois",
    "indiana",
    "iowa",
    "kansas",
    "kentucky",
    "louisiana",
    "maine",
    "maryland",
    "massachusetts",
    "michigan",
    "minnesota",
    "mississippi",
    "missouri",
    "montana",
    "nebraska",
    "nevada",
    "new hampshire",
    "new jersey",
    "new mexico",
    "north carolina",
    "north dakota",
    "ohio",
    "oklahoma",
    "oregon",
    "pennsylvania",
    "rhode island",
    "south carolina",
    "south dakota",
    "tennessee",
    "texas",
    "utah",
    "vermont",
    "virginia",
    "washington",
    "west virginia",
    "wisconsin",
    "wyoming",
    "district of columbia",
)


def _fold_token(text: str) -> str:
    """Normalize one token/phrase for matching: NFKD, strip combining marks
    (å→a; æ/ø have no decomposition and fold to themselves), casefold,
    collapse whitespace. Hyphens are preserved — they are word-continuation
    characters, not separators."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().casefold()


def _fold(text: str) -> str:
    """Normalize a place text for matching (see `_fold_token`); en/em dashes
    become plain hyphens first so they behave as word-continuation too."""
    return _fold_token(re.sub(r"[\u2013\u2014]", "-", text))


_NON_WORKPLACE_TOKEN = re.compile(
    r"(?<![\w-])(?:"
    + "|".join(re.escape(_fold_token(t)) for t in _NON_WORKPLACE_TOKENS)
    + r")(?![\w-])"
)
# The lookarounds wrap the WHOLE grouped alternation so short tokens ("uk",
# "usa", "oslo", ...) never match inside unrelated words ("Duke", "Medusa").
_NON_DENMARK_RE = re.compile(
    r"(?<![\w-])(?:"
    + "|".join(re.escape(_fold_token(t)) for t in NON_DENMARK_TOKENS)
    + r")(?![\w-])"
)

# City-level non-Denmark geographies: in a comma-separated workplace list a
# city is an ALTERNATIVE place ("Copenhagen, London, Berlin" lists three
# workplaces), not a qualifier of the preceding place name. Countries and
# regions (incl. US states), by contrast, DO qualify a preceding place name
# ("Copenhagen, Sweden" is a Copenhagen in Sweden) — that subset drives the
# later-segment contradiction taint below.
_NON_DENMARK_LOCALITY_TOKENS = frozenset(
    _fold_token(t)
    for t in (
        "stockholm",
        "oslo",
        "helsinki",
        "berlin",
        "hamburg",
        "münchen",
        "warsaw",
        "warszawa",
        "krakow",
        "prague",
        "praha",
        "vienna",
        "wien",
        "amsterdam",
        "rotterdam",
        "brussels",
        "bruxelles",
        "zurich",
        "zürich",
        "geneva",
        "london",
        "paris",
        "madrid",
        "barcelona",
        "milan",
        "rome",
        "dublin",
        "lisbon",
        "athens",
        "athen",
        "zagreb",
        "belgrade",
        "bucharest",
        "sofia",
        "toronto",
        "vancouver",
        "new york",
        "san francisco",
        "boston",
        "seattle",
        "austin",
    )
)
_NON_DENMARK_COUNTRY_TOKENS = tuple(
    t for t in NON_DENMARK_TOKENS if _fold_token(t) not in _NON_DENMARK_LOCALITY_TOKENS
)
_NON_DENMARK_COUNTRY_RE = re.compile(
    r"(?<![\w-])(?:"
    + "|".join(re.escape(_fold_token(t)) for t in _NON_DENMARK_COUNTRY_TOKENS)
    + r")(?![\w-])"
)

# Near/exclusion phrasing: a component containing any of these cannot qualify
# a municipality match ("near Copenhagen", "bortset fra København").
_QUALIFIER_PHRASE = re.compile(
    r"(?<![\w-])(?:near|nær|omkring|around|outside|not|excluding|excluded|excludes|"
    r"undtagen|ekskl\w*|bortset\s+fra|ikke|except|apart\s+from)(?![\w-])",
    re.IGNORECASE,
)
# Broad qualifiers directly attached to a municipality match ("Greater
# Copenhagen", "Copenhagen area") make the component ambiguous, not in-area.
_PREFIX_QUALIFIER = frozenset(
    {"greater", "større", "stor", "metro", "metropolitan", "storkøbenhavn", "approx", "ca"}
)
_SUFFIX_QUALIFIER = frozenset({"area", "region", "omegn", "surroundings", "metropolitan", "wide"})

# Explicitly supported spellings of a configured municipality (matched both
# directions, before Unicode folding, so "København" ↔ "Copenhagen").
_SPELLING_ALIASES: dict[str, tuple[str, ...]] = {
    "københavn": ("copenhagen",),
    "copenhagen": ("københavn",),
    "århus": ("aarhus",),
    "aarhus": ("århus",),
    "lyngby-taarbæk": ("kongens lyngby",),
    "kongens lyngby": ("lyngby-taarbæk",),
}

# Alternative-place separators: a slash/semicolon/plus/newline or the words
# "or"/"eller"/"alternative"/"also possible" split one workplace text into
# independent alternative components ("Copenhagen / Stockholm",
# "Stockholm (alternative: Lyngby)"). Commas split a component into address
# segments but carry hierarchy: a segment naming an explicit non-Denmark
# geography taints the segments before it ("New Copenhagen, Alaska" is one
# place in Alaska, not "New Copenhagen" plus "Alaska").
_ALTERNATIVE_SPLIT = re.compile(
    r"\s*[/;+\n]\s*|\s*\b(?:or|eller|alternative|alternatively|also\s+possible|også(?:\s+mulig)?)\b\s*",
    re.IGNORECASE,
)


def _municipality_forms(municipality: str) -> tuple[str, ...]:
    """All normalized spellings accepted for one configured municipality:
    the folded name, its hyphen-as-space variant, and explicitly supported
    spellings (aliases)."""
    folded = _fold(municipality)
    forms = {folded, _fold(municipality.replace("-", " "))}
    for alias in _SPELLING_ALIASES.get(municipality.strip().casefold(), ()):
        forms.add(_fold(alias))
        forms.add(_fold(alias.replace("-", " ")))
    return tuple(sorted(forms))


def explicit_non_denmark_geography(text: str | None) -> bool:
    """True only when the text explicitly names a non-Denmark geography
    (word-bounded). Bare `Remote`/`Worldwide`/`Europe`, regional hits and
    unrecognized text are NOT mismatches (unknown beats unsupported)."""
    if not text:
        return False
    return _NON_DENMARK_RE.search(_fold(text)) is not None


# Folded forms of the known non-Denmark geographies: a configured municipality
# whose own name is on this list is a KNOWN FOREIGN locality (e.g. a
# deliberately configured "Berlin"), so a matching country segment next to it
# ("Berlin, Germany") is consistent rather than contradictory.
_FOREIGN_LOCALITY_FOLDS = frozenset(_fold_token(t) for t in NON_DENMARK_TOKENS)


def _municipality_is_foreign_locality(municipality: str) -> bool:
    """True when the configured municipality is itself a known non-Denmark
    locality (its folded name, or the hyphen-as-space variant, is a listed
    non-Denmark token)."""
    return (
        _fold(municipality) in _FOREIGN_LOCALITY_FOLDS
        or _fold(municipality.replace("-", " ")) in _FOREIGN_LOCALITY_FOLDS
    )


# The three possible workplace/area verdicts.
Verdict = Literal["in_area", "outside_area", "unresolved"]


@dataclass(frozen=True)
class PlaceVerdict:
    """The area verdict for ONE workplace text: "in_area" (a place component
    matches a configured municipality or a supported spelling),
    "outside_area" (supported place evidence establishes a locality outside
    the configured area) or "unresolved" (no supported place evidence, or only
    broad/near/ambiguous wording)."""

    verdict: Verdict
    municipality: str | None = None
    detail: str = ""


@lru_cache(maxsize=16)
def _municipality_patterns_cached(
    municipalities: tuple[str, ...],
) -> tuple[tuple[str, str, re.Pattern[str]], ...]:
    """Precompiled (municipality, folded form, pattern) triples for one verdict
    computation, ordered so the municipalities' own folded forms match first
    (so "København K" records "København"), then explicitly supported spelling
    aliases (so "Copenhagen" also matches a "København" entry)."""
    out: list[tuple[str, str, re.Pattern[str]]] = []
    aliases: list[tuple[str, str, re.Pattern[str]]] = []
    for municipality in municipalities:
        folded = _fold(municipality)
        for form in (folded, _fold(municipality.replace("-", " "))):
            out.append(
                (municipality, form, re.compile(r"(?<![\w-])" + re.escape(form) + r"(?![\w-])"))
            )
        for alias in _SPELLING_ALIASES.get(municipality.strip().casefold(), ()):
            for form in (_fold(alias), _fold(alias.replace("-", " "))):
                aliases.append(
                    (municipality, form, re.compile(r"(?<![\w-])" + re.escape(form) + r"(?![\w-])"))
                )
    return tuple(out) + tuple(aliases)


def _municipality_patterns(
    municipalities: Sequence[str],
) -> tuple[tuple[str, str, re.Pattern[str]], ...]:
    """Cached precompiled patterns for one verdict computation (the area list
    is small and changes rarely, so the cache is bounded and keyed by it)."""
    return _municipality_patterns_cached(tuple(municipalities))


# Danish district suffixes that may follow a municipality name as a separate
# token ("København K") without making the match partial. "ø" is the folded
# Danish Ø suffix (NFKD does not decompose it, so it stays "ø"); "o" accepts
# the ASCII spelling of the same suffix.
_DISTRICT_SUFFIX = frozenset({"k", "s", "n", "e", "v", "o", "ø", "c", "nv", "ne", "sv", "se"})


def _segment_matches(
    segment: str, patterns: Sequence[tuple[str, str, re.Pattern[str]]]
) -> list[tuple[str, str, re.Match[str]]]:
    """All (municipality, form, match) whose phrase occurs in the segment on
    token edges, skipping matches with a broad qualifier attached ("Greater
    Copenhagen", "Copenhagen area"). Near/exclusion phrases and contradictory
    geography are handled by the caller (they taint, not silently disqualify
    a full place name like "Berlin, Germany" under a configured "Berlin")."""
    out: list[tuple[str, str, re.Match[str]]] = []
    for municipality, form, pattern in patterns:
        for match in pattern.finditer(segment):
            before = segment[: match.start()].rstrip(" ,;:-()[]")
            after = segment[match.end() :].lstrip(" ,;:-()[]")
            prev_word = re.search(r"([\w-]+)$", before)
            next_word = re.match(r"([\w-]+)", after)
            prev = prev_word.group(1).casefold() if prev_word else ""
            nxt = next_word.group(1).casefold() if next_word else ""
            if prev in _PREFIX_QUALIFIER or nxt in _SUFFIX_QUALIFIER:
                continue
            out.append((municipality, form, match))
    return out


def _match_is_place_name(segment: str, match: re.Match[str]) -> bool:
    """True when the match IS the segment's whole place name (modulo
    punctuation and an optional Danish district suffix) — "Berlin" in
    "berlin" is the place name, while "copenhagen" in "new copenhagen" is only
    part of a different place name."""
    remainder = (segment[: match.start()] + " " + segment[match.end() :]).strip(" ,;:-()[]")
    tokens = [t for t in re.findall(r"[\w-]+", remainder) if t not in _DISTRICT_SUFFIX]
    return not tokens


def _segment_is_bare(segment: str) -> bool:
    """True when the segment carries only bare remote/broad-region wording."""
    return not _NON_WORKPLACE_TOKEN.sub(" ", segment).strip(" ,;:-()[]")


# Country-level wording: naming only the country supplies no locality, so it
# can never establish an outside-area workplace ("near Copenhagen, Denmark"
# stays unresolved — unknown beats unsupported).
_COUNTRY_ONLY_RE = re.compile(r"(?<![\w-])(?:denmark|danmark|dk)(?![\w-])")


def _segment_is_country_only(segment: str) -> bool:
    """True when the segment carries only country-level wording ("Denmark")."""
    return bool(_COUNTRY_ONLY_RE.search(segment)) and not _COUNTRY_ONLY_RE.sub(" ", segment).strip(
        " ,;:-()[]"
    )


def _later_segment_taint(segments: list[str], index: int) -> bool:
    """Whether segments AFTER `segments[index]` place its place name in a
    non-Denmark country/region ("Copenhagen, Sweden"). The scan stops at the
    first later non-bare segment that establishes a boundary: a country-only
    segment ("Copenhagen, Denmark, Stockholm, Sweden" — the Denmark suffix
    closes the Copenhagen place, so the later Sweden belongs to Stockholm),
    or a segment naming another specific foreign place ("Copenhagen,
    Stockholm, Sweden" — Stockholm is a new alternative). Other locality text
    (districts, streets) keeps the scan running, so "Copenhagen, Nørrebro,
    Sweden" still taints."""
    for later in segments[index + 1 :]:
        if _segment_is_bare(later):
            continue
        if _NON_DENMARK_COUNTRY_RE.search(later):
            return True
        if _NON_DENMARK_RE.search(later) or _segment_is_country_only(later):
            return False
    return False


def place_verdict(text: str | None, municipalities: Sequence[str]) -> PlaceVerdict:
    """The shared conservative area verdict for one workplace text (M05A).

    Alternative place components are assessed independently (OR): one
    qualifying segment makes the text in-area ("Copenhagen / Stockholm",
    "Stockholm (alternative: Lyngby)"). Within one component, comma-separated
    segments carry address hierarchy: a segment naming an explicit
    non-Denmark geography taints partial matches ("New Copenhagen, Alaska"
    cannot qualify on "Copenhagen"), while a full place-name match still
    qualifies ("Berlin, Germany" under a configured "Berlin"). When nothing
    qualifies, supported place evidence that establishes a locality outside
    the configured area is "outside_area"; bare remote/broad-region wording,
    near/exclusion-only and broad-qualified segments stay "unresolved", as
    does a remaining address hierarchy that supplies only a country
    ("near Copenhagen, Denmark" names no locality).
    """
    if not text or not text.strip():
        return PlaceVerdict("unresolved", detail="no workplace text")
    # Newline-separated alternatives are split on the RAW text, before
    # whitespace normalization collapses the newlines into plain spaces:
    # "Copenhagen\nStockholm" is two alternative places, not one run-together
    # phrase (the documented newline-alternative behavior).
    components: list[str] = []
    for raw_line in re.split(r"\n+", text):
        components.extend(c for c in _ALTERNATIVE_SPLIT.split(_fold(raw_line)) if c.strip())
    patterns = _municipality_patterns(municipalities)
    all_patterns = tuple(pattern for _, _, pattern in patterns)
    outside_detail: str | None = None
    for component in components:
        segments = [s for s in component.split(",") if s.strip()]
        if not segments:
            continue
        any_contradictory = any(
            _NON_DENMARK_RE.search(seg) for seg in segments if not _segment_is_bare(seg)
        )
        for index, segment in enumerate(segments):
            if _segment_is_bare(segment):
                continue
            if _QUALIFIER_PHRASE.search(segment):
                continue  # near/exclusion phrasing cannot qualify
            # Address hierarchy: a later comma segment naming an explicit
            # non-Denmark COUNTRY or region places this segment's place name
            # there ("Copenhagen, Sweden" is a Copenhagen in Sweden, not the
            # configured Danish Copenhagen), so it taints even a whole
            # place-name match — unless the configured municipality is itself
            # a known foreign locality ("Berlin, Germany" under a configured
            # "Berlin" stays consistent). The scan stops at an established
            # boundary (a country-only segment or another specific foreign
            # place), so "Copenhagen, Denmark, Stockholm, Sweden" keeps the
            # supported Copenhagen workplace.
            later_contradictory = _later_segment_taint(segments, index)
            for municipality, form, match in _segment_matches(segment, patterns):
                if any_contradictory and not _match_is_place_name(segment, match):
                    # A different locality carries this token ("New
                    # Copenhagen, Alaska"): the token alone cannot qualify.
                    continue
                if (
                    later_contradictory
                    and _match_is_place_name(segment, match)
                    and not _municipality_is_foreign_locality(municipality)
                ):
                    # "Copenhagen, Sweden": the whole place name sits in a
                    # segment that a later segment places outside Denmark.
                    continue
                return PlaceVerdict(
                    "in_area",
                    municipality=municipality,
                    detail=f'place component match "{form}" (municipality "{municipality}")',
                )
        for segment in segments:
            if _segment_is_bare(segment):
                continue
            if _segment_is_country_only(segment):
                # A country suffix alone names no locality: it neither
                # qualifies the component nor establishes an outside-area
                # workplace ("near Copenhagen, Denmark" stays unresolved).
                continue
            token = _NON_DENMARK_RE.search(segment)
            if token:
                outside_detail = f'explicit non-Denmark geography "{token.group(0)}"'
                break
            if _QUALIFIER_PHRASE.search(segment) or any(
                pattern.search(segment) for pattern in all_patterns
            ):
                # A municipality appears only behind a near/exclusion or broad
                # qualifier: ambiguous, cannot qualify and does not establish
                # an outside-area workplace either.
                continue
            outside_detail = "supported place evidence matches no configured area entry"
            break
    if outside_detail is not None:
        return PlaceVerdict("outside_area", detail=outside_detail)
    return PlaceVerdict("unresolved", detail="no supported place evidence in the text")


@dataclass(frozen=True)
class WorkplaceAssessment:
    """One workplace verdict traced to its contributing field and source.

    `verdict` is "in_area" (a supported workplace matches a configured area
    entry), "outside_area" (supported workplace evidence exists but matches
    no configured area entry) or "unresolved" (no supported workplace
    evidence). `evidence` is the human-readable explanation naming the
    matched workplace field and its source.
    """

    verdict: Verdict
    municipality: str | None = None
    field: str | None = None
    source_key: str | None = None
    evidence: str = ""


def _is_workplace_text(text: str) -> bool:
    """True when the text carries more than bare remote/broad-region wording
    (checked on the folded text, so Danish broad-region tokens fold too)."""
    return bool(_NON_WORKPLACE_TOKEN.sub(" ", _fold(text)).strip(" ,;:-()[]"))


def _source_of(provenance: dict[str, object] | None, field: str) -> str | None:
    prov = provenance.get(field) if provenance else None
    if isinstance(prov, dict):
        source = prov.get("source_key")
        if isinstance(source, str) and source:
            return source
    return None


def assess_workplace(
    location_text: str | None,
    geography_text: str | None,
    municipalities: Sequence[str],
    *,
    provenance: dict[str, object] | None = None,
    location_workplace_sources: frozenset[str] | set[str] = frozenset(),
    geography_workplace_sources: frozenset[str] | set[str] = frozenset(),
) -> WorkplaceAssessment:
    """Assess the workplace from supported fields traced to their sources.

    `location_workplace_sources` / `geography_workplace_sources` are the
    source keys whose respective field mapping is a supported (alternate)
    workplace; a field whose contributing source is not in its set (or whose
    meaning is otherwise unclear) is not workplace evidence. A `location_text`
    with NO provenance source at all still counts (direct/unit use), while a
    `geography_text` without provenance never does (mixed-field meaning).
    """
    candidates: list[tuple[str, str, str | None]] = []
    excluded: list[str] = []
    loc_src = _source_of(provenance, "location_text")
    geo_src = _source_of(provenance, "geography_text")
    if location_text and location_text.strip():
        if loc_src is None or loc_src in location_workplace_sources:
            candidates.append(("location_text", location_text, loc_src))
        else:
            excluded.append(f"location_text (source {loc_src}: not a workplace mapping)")
    if geography_text and geography_text.strip():
        if geo_src is not None and geo_src in geography_workplace_sources:
            candidates.append(("geography_text", geography_text, geo_src))
        else:
            excluded.append(
                "geography_text (source "
                + (geo_src or "unknown")
                + ": candidate restriction / broad region, not a workplace)"
            )
    workplace_texts = [(f, t, s) for f, t, s in candidates if _is_workplace_text(t)]
    non_workplace_only = [f for f, t, _ in candidates if not _is_workplace_text(t)]
    if not workplace_texts:
        if candidates and non_workplace_only:
            detail = (
                "only bare remote/broad-region wording ("
                + ", ".join(sorted(set(non_workplace_only)))
                + ") supplies no local workplace"
            )
        elif excluded:
            detail = "no supported workplace field: " + "; ".join(excluded)
        else:
            detail = "no workplace evidence at all"
        return WorkplaceAssessment("unresolved", evidence=f"workplace unresolved — {detail}")
    # M05A: one shared conservative place verdict per candidate text; the
    # first in-area candidate wins, then the first outside-area candidate,
    # otherwise the workplace stays unresolved.
    outside: tuple[str, str, str | None, PlaceVerdict] | None = None
    verdicts: list[tuple[str, str, PlaceVerdict]] = []
    for field, text, src in workplace_texts:
        verdict = place_verdict(text, municipalities)
        verdicts.append((field, text, verdict))
        if verdict.verdict == "in_area":
            src_note = f", source {src}" if src else ""
            return WorkplaceAssessment(
                "in_area",
                municipality=verdict.municipality,
                field=field,
                source_key=src,
                evidence=(
                    f'workplace match "{verdict.municipality}" in field {field}{src_note} '
                    f'({verdict.detail}; text "{text}")'
                ),
            )
        if verdict.verdict == "outside_area" and outside is None:
            outside = (field, text, src, verdict)
    if outside is not None:
        field, text, src, verdict = outside
        fields = ", ".join(sorted({f for f, _, _ in workplace_texts}))
        srcs = ", ".join(sorted({s for _, _, s in workplace_texts if s}))
        return WorkplaceAssessment(
            "outside_area",
            field=field,
            source_key=src,
            evidence=(
                f"supported workplace evidence present (field(s) {fields}"
                + (f", source(s) {srcs}" if srcs else "")
                + f') establishes no configured area entry ({verdict.detail}; text "{text}")'
            ),
        )
    details = "; ".join(f"{field}: {verdict.detail}" for field, _text, verdict in verdicts)
    return WorkplaceAssessment(
        "unresolved", evidence=f"workplace unresolved — no qualifying place component ({details})"
    )


def workplace_sources_from_config(
    sources: Mapping[str, SourceConfig],
) -> tuple[frozenset[str], frozenset[str]]:
    """(location_workplace_sources, geography_workplace_sources) for the
    configured sources, by provider adapter kind."""
    loc: set[str] = set()
    geo: set[str] = set()
    for key, cfg in sources.items():
        kind = cfg.provider_kind
        if kind in WORKPLACE_LOCATION_KINDS:
            loc.add(key)
        if kind in WORKPLACE_GEOGRAPHY_KINDS:
            geo.add(key)
    return frozenset(loc), frozenset(geo)
