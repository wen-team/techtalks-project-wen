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
import unicodedata
from dataclasses import dataclass, field

from django.contrib.gis.db.models.functions import Distance
from rapidfuzz import fuzz, process

from .models import Landmark, LandmarkAlias

WEIGHTS = {"name": 0.55, "category": 0.15, "area": 0.15, "distance": 0.15}
MIN_NAME_SCORE = 80          # ignore aliases less similar than this (0-100)
MAX_DISTANCE_M = 5000        # further than 5 km from `near` gets 0 distance points
STRIPPED_PENALTY = 0.95      # small penalty when we only match after removing words
SAME_PLACE_M = 100           # same category closer than this = the same place mapped twice in OSM

# Words that mean the same thing in names: "St. Charbel" == "Saint Charbel" == "Mar Charbel"
SYNONYMS = {"saint": "mar", "st": "mar", "sainte": "mar", "san": "mar", "مار": "mar"}

# Words in the mention that tell us the kind of place (Arabizi, English, Arabic)
CATEGORY_WORDS = {
    "amenity=place_of_worship": ["church", "kanise", "kniseh", "kenise", "kanisa", "كنيسة", "كنيسه",
                                 "mosque", "jame3", "masjed", "جامع", "مسجد"],
    "amenity=pharmacy": ["pharmacy", "saydaliye", "saydaliyye", "saydalieh", "صيدلية", "صيدليه"],
    "amenity=fuel": ["station", "mahatta", "m7atta", "benzine", "محطة", "محطه"],
    "amenity=bank": ["bank", "بنك"],
    "amenity=school": ["school", "madrase", "madrasa", "مدرسة", "مدرسه"],
    "amenity=hospital": ["hospital", "mostachfa", "mustashfa", "مستشفى"],
    "shop=supermarket": ["supermarket", "market", "سوبرماركت"],
    "shop=bakery": ["bakery", "forn", "فرن"],
}

# Ways people write our areas
AREA_WORDS = {
    "Hamra": ["hamra", "7amra", "حمرا", "الحمرا"],
    "Jdeideh": ["jdeideh", "jdeide", "jdaide", "jdeidet", "جديدة", "الجديدة", "جديده"],
    "Jounieh": ["jounieh", "jounie", "jouniyeh", "جونية", "جونيه"],
}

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
AREA_WORDS = {area: {normalize(w) for w in words} for area, words in AREA_WORDS.items()}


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
    area = next((a for a, keys in AREA_WORDS.items() if keys & set(words)), None)
    hint_words = set().union(*CATEGORY_WORDS.values(), *AREA_WORDS.values())
    stripped = [w for w in words if w not in hint_words]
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


def name_scores(full, stripped):
    """Best fuzzy score (0-100) per landmark id, over all its aliases."""
    aliases = list(LandmarkAlias.objects.values_list("landmark_id", "alias"))
    choices = [normalize(alias) for _, alias in aliases]
    best = {}

    queries = [(full, 1.0)]
    if stripped and stripped != full:
        queries.append((stripped, STRIPPED_PENALTY))

    for query, factor in queries:
        matches = process.extract(query, choices, scorer=text_similarity,
                                  score_cutoff=MIN_NAME_SCORE, limit=None)
        for _choice, score, index in matches:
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
    area:    optional area we already know, e.g. "Jdeideh"
    near:    optional Point (srid 4326) we expect to be close, e.g. the shop location
    """
    full, stripped, categories, area_in_text = parse_mention(mention)
    area = area or area_in_text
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
            "area": 1.0 if area and landmark.area.lower() == area.lower() else 0.0,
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
