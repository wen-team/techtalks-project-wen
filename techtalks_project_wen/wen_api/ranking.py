"""
PW-17: rank landmarks for a mention like "kanise mar charbel".

Many landmarks share a name (Mar Charbel church in Hamra, Jdeideh and Jounieh,
plus a bakery and a butcher). We give every candidate a score from 4 signals
and return the best ones:

    name      how close the text is to one of the landmark's aliases
    category  the mention says "church" / "pharmacy"... and the landmark is one
    area      the landmark is in the area we were told (or that the text names)
    distance  the landmark is close to a known point (the shop, another landmark)

The signals are kept per candidate ("features") so we can later train an ML
model on drivers' "Arrived" data instead of using hand-picked weights.
"""
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field

from django.contrib.gis.db.models.functions import Distance
from django.db.models import Count, Max
from rapidfuzz import fuzz, process

from .models import Landmark, LandmarkAlias, Place

WEIGHTS = {"name": 0.55, "category": 0.15, "area": 0.15, "distance": 0.15}
MIN_NAME_SCORE = 80          # ignore aliases less similar than this (0-100)
MAX_DISTANCE_M = 5000        # further than 5 km from `near` gets 0 distance points
STRIPPED_PENALTY = 0.95      # small penalty when we only match after removing words
SAME_PLACE_M = 100           # same category closer than this = the same place mapped twice in OSM
CACHE_SECONDS = 300          # aliases and areas are re-read from the database at most every 5 min

# Words that mean the same thing in names: "St. Charbel" == "Saint Charbel" == "Mar Charbel"
SYNONYMS = {"saint": "mar", "st": "mar", "sainte": "mar", "san": "mar", "مار": "mar"}

# Words in the mention that tell us the kind of place (Arabizi, English, Arabic)
CATEGORY_WORDS = {
    # with the "-it/-et" forms people write before a name: "kanisit mar elias", "jem3et el amin"
    "amenity=place_of_worship": ["church", "kanise", "kniseh", "kenise", "kanisa", "كنيسة", "كنيسه",
                                 "kanisit", "kniset", "kaniset", "kenisit",
                                 "mosque", "jame3", "jem3", "jem3et", "jami3", "masjed", "masjid",
                                 "جامع", "مسجد"],
    "amenity=pharmacy": ["pharmacy", "saydaliye", "saydaliyye", "saydalieh", "saydaliyet", "saydaliyyet",
                         "صيدلية", "صيدليه"],
    "amenity=fuel": ["station", "mahatta", "m7atta", "benzine", "محطة", "محطه"],
    "amenity=bank": ["bank", "بنك"],
    "amenity=school": ["school", "madrase", "madrasa", "مدرسة", "مدرسه"],
    "amenity=hospital": ["hospital", "mostachfa", "mustashfa", "mestashfa", "mostashfa", "مستشفى"],
    "shop=supermarket": ["supermarket", "market", "سوبرماركت"],
    "shop=bakery": ["bakery", "forn", "فرن"],
}

# Areas come from the Place table (PW-24: every town and neighbourhood in Lebanon).
# These are extra spellings people use that OSM does not have.
AREA_SPELLINGS = [
    ["hamra", "7amra", "حمرا", "الحمرا"],
    ["jdeideh", "jdeide", "jdaide", "jdeidet", "jdeidet el matn", "جديدة", "الجديدة", "جديده"],
    ["jounieh", "jounie", "jouniyeh", "جونية", "جونيه"],
]

# Small words around names ("spinneys b jounieh", "7ad el kanise") that are not part of a name
STOP_WORDS = ["b", "bi", "fi", "fe", "in", "at", "near", "next", "to", "the", "el", "al",
              "7ad", "had", "janb", "2abel", "abel", "ba3d", "ب", "في", "حد", "جنب", "قبل", "بعد"]

ARABIC_DIACRITICS = re.compile(r"[\u064B-\u0652\u0670\u0640]")  # tashkeel + tatweel


def normalize(text):
    """Lowercase, remove accents and Arabic diacritics, unify letters and synonyms."""
    text = text.lower()
    text = ARABIC_DIACRITICS.sub("", text)
    text = text.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي"}))
    # é -> e, â -> a ... (only for Latin letters, Arabic stays as is)
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", " ", text)  # punctuation -> space ("st." -> "st")
    return " ".join(SYNONYMS.get(word, word) for word in text.split())


# normalize() the keyword lists once so they match normalized text
CATEGORY_WORDS = {cat: {normalize(w) for w in words} for cat, words in CATEGORY_WORDS.items()}
STOP_WORDS = {normalize(w) for w in STOP_WORDS}

_cache = {}


def _cached(key, model, build):
    """
    Build something from a table once and reuse it. Rebuilt after CACHE_SECONDS, or as soon
    as the table's row count or last id changes (e.g. after an import or in tests).
    """
    stats = model.objects.aggregate(n=Count("id"), last=Max("id"))
    signature = (stats["n"], stats["last"])
    hit = _cache.get(key)
    if hit and hit[0] == signature and time.monotonic() - hit[1] < CACHE_SECONDS:
        return hit[2]
    value = build()
    _cache[key] = (signature, time.monotonic(), value)
    return value


def area_lookup():
    """normalized spelling of an area -> all spellings of that area (Arabic, English, Arabizi)."""
    def build():
        groups = [
            {normalize(n) for n in (p.name, p.name_ar, p.name_en) if n}
            for p in Place.objects.only("name", "name_ar", "name_en")
        ]
        groups += [{normalize(s) for s in spellings} for spellings in AREA_SPELLINGS]
        lookup = {}
        for group in groups:
            merged = {s for s in group if len(s) >= 3}
            for spelling in list(merged):        # two places sharing a spelling = one area
                merged |= lookup.get(spelling, frozenset())
            merged = frozenset(merged)
            for spelling in merged:
                lookup[spelling] = merged
        return lookup
    return _cached("areas", Place, build)


def find_area(words):
    """
    The area written in the mention: (all its spellings, positions of its words).
    People write the area last ("mar charbel jdeideh"), so the right-most match wins.
    """
    lookup = area_lookup()
    best = None  # (end, size, group, positions)
    for size in (3, 2, 1):
        for start in range(len(words) - size + 1):
            group = lookup.get(" ".join(words[start:start + size]))
            if group:
                found = (start + size, size, group, set(range(start, start + size)))
                if best is None or found[:2] > best[:2]:
                    best = found
    return (best[2], best[3]) if best else (None, set())


KIND_RANK = {"city": 0, "town": 1, "suburb": 2, "quarter": 3, "village": 4, "neighbourhood": 5}


def area_centers():
    """normalized spelling of a place -> its location (the biggest place when names repeat)."""
    def build():
        centers = {}
        places = sorted(Place.objects.only("name", "name_ar", "name_en", "kind", "location"),
                        key=lambda p: KIND_RANK.get(p.kind, 9), reverse=True)
        for p in places:  # bigger places last, so they win
            for n in (p.name, p.name_ar, p.name_en):
                if n:
                    centers[normalize(n)] = p.location
        return centers
    return _cached("centers", Place, build)


def area_center(spellings):
    """Location of an area given all its spellings (from find_area), or None."""
    centers = area_centers()
    for spelling in sorted(spellings or ()):
        if spelling in centers:
            return centers[spelling]
    return None


@dataclass
class Candidate:
    landmark: Landmark
    score: float                                   # 0..1, higher is better
    features: dict = field(default_factory=dict)   # the 4 signals, each 0..1
    matched_alias: str = ""


def parse_mention(mention):
    """Split the mention into: words for name matching, category hints, area hint."""
    words = normalize(mention).split()
    categories = {cat for cat, keys in CATEGORY_WORDS.items() if keys & set(words)}
    area, area_positions = find_area(words)
    hint_words = set().union(*CATEGORY_WORDS.values(), STOP_WORDS)
    stripped = [w for i, w in enumerate(words) if w not in hint_words and i not in area_positions]
    if area and not stripped:  # nothing left but the area: it is the name ("kanisit mar elias")
        stripped = [w for w in words if w not in hint_words]
        area = None
    return " ".join(words), " ".join(stripped), categories, area


def text_similarity(a, b, **kwargs):
    """
    0-100. token_set_ratio alone gives 100 when one text is inside the other
    ("forn" vs "forn mar charbel"), so we average it with token_sort_ratio,
    which also cares about the words that are missing.
    """
    return (fuzz.token_set_ratio(a, b) + fuzz.token_sort_ratio(a, b)) / 2


def meters_between(p1, p2):
    """Distance in metres between two lon/lat points (haversine formula)."""
    lon1, lat1, lon2, lat2 = map(math.radians, (p1.x, p1.y, p2.x, p2.y))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6_371_000 * 2 * math.asin(math.sqrt(a))


def alias_choices():
    """All aliases once, normalized: [(landmark_id, alias)] and the texts to fuzzy-match."""
    def build():
        aliases = list(LandmarkAlias.objects.values_list("landmark_id", "alias"))
        return aliases, [normalize(alias) for _, alias in aliases]
    return _cached("aliases", LandmarkAlias, build)


def name_scores(full, stripped):
    """Best fuzzy score (0-100) per landmark id, over all its aliases."""
    aliases, choices = alias_choices()
    best = {}

    queries = [(full, 1.0)]
    if stripped and stripped != full:
        queries.append((stripped, STRIPPED_PENALTY))

    for query, factor in queries:
        # Fast first pass in C: an average of 80 needs token_set_ratio >= 60.
        # Then the exact score only for those few (keeps search fast with 20,000+ aliases).
        rough = process.extract(query, choices, scorer=fuzz.token_set_ratio,
                                score_cutoff=2 * MIN_NAME_SCORE - 100, limit=None)
        matches = [(c, text_similarity(query, c), i) for c, _, i in rough]
        for _choice, score, index in matches:
            if score < MIN_NAME_SCORE:
                continue
            if len(choices[index]) < 3:  # tiny names like "ab" match everything (PW-5 lesson)
                continue
            landmark_id, alias = aliases[index]
            score *= factor
            if score > best.get(landmark_id, (0, ""))[0]:
                best[landmark_id] = (score, alias)
    return best


def rank_landmarks(mention, area=None, near=None, limit=3):
    """
    Return the top `limit` Candidates for a mention.

    mention: text from the NLP, e.g. "kanise mar charbel"
    area:    optional area we already know, e.g. "Jdeideh" (any spelling of a Place works),
             or the set of spellings find_area() returns
    near:    optional Point (srid 4326) we expect to be close, e.g. the shop location
    """
    full, stripped, categories, area_in_text = parse_mention(mention)
    if isinstance(area, str) and area:  # an area we were given: all its known spellings
        area = area_lookup().get(normalize(area)) or frozenset({normalize(area)})
    elif not area:  # (a set of spellings, from find_area, is used as it is)
        area = area_in_text
    best = name_scores(full, stripped)
    if not best:
        return []

    landmarks = Landmark.objects.filter(id__in=best)
    if near is not None:
        landmarks = landmarks.annotate(distance=Distance("location", near))

    # only the signals we have information for count (no area given -> area is ignored)
    active = {"name": True, "category": bool(categories), "area": bool(area), "distance": near is not None}
    total_weight = sum(WEIGHTS[k] for k, on in active.items() if on)

    candidates = []
    for landmark in landmarks:
        name_score, alias = best[landmark.id]
        features = {
            "name": name_score / 100,
            "category": 1.0 if landmark.category in categories else 0.0,
            "area": 1.0 if area and ({normalize(landmark.area), normalize(landmark.area_ar)} & area) else 0.0,
            "distance": max(0.0, 1 - landmark.distance.m / MAX_DISTANCE_M) if near is not None else 0.0,
        }
        score = sum(WEIGHTS[k] * v for k, v in features.items() if active[k]) / total_weight
        candidates.append(Candidate(landmark, round(score, 3), features, alias))

    candidates.sort(key=lambda c: c.score, reverse=True)

    # OSM sometimes has the same place twice (a point + a building): keep the best one
    unique = []
    for c in candidates:
        duplicate = any(
            k.landmark.category == c.landmark.category
            and meters_between(k.landmark.location, c.landmark.location) < SAME_PLACE_M
            for k in unique
        )
        if not duplicate:
            unique.append(c)
    return unique[:limit]
