"""Real landmark resolver: free text -> candidate landmarks from the database.

Same interface as the development mock (wen_web/services/base.py).
"""

from __future__ import annotations

import math
import time

from django.contrib.gis.geos import Point
from rapidfuzz import fuzz, process
from wen_web.services import types as t
from wen_web.services.base import LandmarkResolver
from wen_web.services.mock_resolver import (
    MIN_SCORE,
    PARTIAL,
    STRONG,
    _distinctive_tokens_match,
    detect_language,
    extract_hints,
    tokenize,
)

from . import models as orm
from .ranking import area_center, find_area, normalize, parse_mention, rank_landmarks

MAX_CANDIDATES = 3
CACHE_SECONDS = 300  # the index is rebuilt from the database at most every 5 minutes

AREA_AR = {"Hamra": "الحمرا", "Jdeideh": "الجديدة", "Jounieh": "جونية"}
# OSM tag -> the simple category keys the frontend knows. Everything else is "landmark".
CATEGORY = {
    "amenity=hospital": "hospital",
    "amenity=clinic": "hospital",
    "amenity=university": "university",
    "amenity=college": "university",
    "shop=mall": "mall",
}


def _quality(score: float) -> str:
    return "strong" if score >= STRONG else "partial" if score >= PARTIAL else "weak"


def _to_landmark(lm: orm.Landmark) -> t.Landmark:
    return t.Landmark(
        id=str(lm.id),
        name=lm.name_en or lm.name,
        name_ar=lm.name_ar,
        category=CATEGORY.get(lm.category, "landmark"),
        area=lm.area,
        area_ar=lm.area_ar or AREA_AR.get(lm.area, ""),  # PW-24 fills area_ar from Place
        lat=lm.location.y,
        lng=lm.location.x,
    )


def _distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(a))


class _Index:
    """All landmarks and aliases in memory, grouped by how many words the alias has."""

    def __init__(self) -> None:
        self.loaded_at = time.monotonic()
        self.landmarks: dict[int, t.Landmark] = {}
        for lm in orm.Landmark.objects.all().iterator():
            self.landmarks[lm.id] = _to_landmark(lm)
        self.by_size: dict[int, tuple[list[str], list[int]]] = {}
        rows = orm.LandmarkAlias.objects.values_list("normalized", "landmark_id").iterator()
        for normalized, landmark_id in rows:
            size = len(normalized.split())
            if size:
                strings, ids = self.by_size.setdefault(size, ([], []))
                strings.append(normalized)
                ids.append(landmark_id)


class DbLandmarkResolver(LandmarkResolver):
    simulated = False

    def __init__(self) -> None:
        self._index: _Index | None = None

    def _get_index(self) -> _Index:
        if self._index is None or time.monotonic() - self._index.loaded_at > CACHE_SECONDS:
            self._index = _Index()
        return self._index

    def get_landmark(self, landmark_id: str) -> t.Landmark | None:
        if not str(landmark_id).isdigit():
            return None
        return self._get_index().landmarks.get(int(landmark_id))

    def resolve(self, text: str, near: tuple[float, float] | None = None) -> t.Resolution:
        """``near`` = (lat, lng) of the customer, when known. It only breaks ties between equal matches."""
        index = self._get_index()
        words = tokenize(text)
        best: dict[int, tuple[float, int, int, int]] = {}  # landmark id -> (score, start, end, words)

        for size, (strings, ids) in index.by_size.items():
            if size > len(words):
                continue
            for i in range(len(words) - size + 1):
                window = words[i : i + size]
                window_tokens = [w for w, _, _ in window]
                window_text = " ".join(window_tokens)
                matches = process.extract(
                    window_text, strings, scorer=fuzz.ratio, score_cutoff=MIN_SCORE * 100, limit=None
                )
                for alias, score, position in matches:
                    if size == 1 and len(alias) <= 4:
                        if score < 100:  # very short single words must match exactly
                            continue
                    elif not _distinctive_tokens_match(alias.split(), window_tokens):
                        continue
                    landmark_id = ids[position]
                    value = score / 100
                    current = best.get(landmark_id)
                    if current is None or (value, size) > (current[0], current[3]):
                        best[landmark_id] = (value, window[0][1], window[-1][2], size)

        def sort_key(item):
            landmark_id, (score, start, _end, size) = item
            lm = index.landmarks[landmark_id]
            distance = _distance_m(near[0], near[1], lm.lat, lm.lng) if near else 0
            return (-round(score, 1), -size, distance, start)

        ranked = sorted(best.items(), key=sort_key)[:MAX_CANDIDATES]
        candidates = [
            t.Candidate(
                landmark=index.landmarks[landmark_id],
                score=score,
                quality=_quality(score),
                matched_text=text[start:end],
            )
            for landmark_id, (score, start, end, _size) in ranked
        ]
        return t.Resolution(
            text=text,
            language=detect_language(text),
            candidates=candidates,
            hints=extract_hints(text),
            simulated=False,
        )

    def resolve_mention(self, mention: str, text: str = "", near: tuple[float, float] | None = None) -> list[t.Candidate]:
        """Rank landmarks for one name the NER found, with rank_landmarks (name, category, area, distance).

        The area can be in the mention ("Spinneys Achrafieh") or anywhere in the full text
        ("kenise mar charbel, 2ab3d el forn, b Jdeideh"). Landmarks often carry a smaller area
        (ABC is in "Mar Mitr", inside Achrafieh), so without ``near`` the centre of the written
        area also counts as a place to be close to.
        """
        _full, stripped, _categories, area = parse_mention(mention)
        if (area is None or not stripped) and text:
            # no area in the mention, or the whole mention is an area name ("mar elias" is
            # also a neighbourhood): use the area written elsewhere in the text, if any
            area = find_area(normalize(text).split())[0] or area
        point = Point(near[1], near[0], srid=4326) if near else area_center(area)
        return [
            t.Candidate(
                landmark=_to_landmark(c.landmark),
                score=c.score,
                quality=_quality(c.score),
                matched_text=mention,
            )
            for c in rank_landmarks(mention, area=area, near=point)
        ]
