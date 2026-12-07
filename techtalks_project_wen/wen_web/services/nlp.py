"""Landmark NER (named-entity recognition) for the frontend.

The NLP lane's model lives on the ``nlp`` branch (``wen_nlp/ner_inference.py``).
``LandmarkNERPredictor.predict(text)`` returns a plain dictionary::

    {
        "text": "ba3d Mar Elias church, tene share3",
        "tokens": ["ba3d", "Mar", "Elias", "church", ",", "tene", "share3"],
        "tags":   ["O", "B-LANDMARK", "I-LANDMARK", "I-LANDMARK", "O", "O", "O"],
        "landmarks": [{"text": "Mar Elias church", "start_token": 1, "end_token": 4}],
    }

Until that model is served behind an API (next sprint), ``MockLandmarkNERPredictor``
returns the *same dictionary* so the UI and the resolver can be built against it.
To switch to the real model later, add a class with the same ``predict`` method
and return it from ``wen_web.services.get_ner_predictor()``.
"""

from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from typing import TypedDict

from .mock_resolver import MockLandmarkResolver
from .types import Resolution

# Same tokenizer as wen_nlp/ner_inference.py: words (Arabizi digits included) and punctuation.
TOKEN_RE = re.compile(r"\w+|[^\w\s]")

LABELS = ("O", "B-LANDMARK", "I-LANDMARK")


class LandmarkSpan(TypedDict):
    text: str
    start_token: int
    end_token: int  # exclusive


class NerPrediction(TypedDict):
    text: str
    tokens: list[str]
    tags: list[str]
    landmarks: list[LandmarkSpan]


class LandmarkNER(ABC):
    """Anything with the same ``predict`` as wen_nlp's LandmarkNERPredictor."""

    simulated: bool = False

    @abstractmethod
    def predict(self, text: str) -> NerPrediction: ...


def extract_spans(words: list[str], tags: list[str]) -> list[LandmarkSpan]:
    """BIO tags -> landmark spans. Same rules as LandmarkNERPredictor._extract_spans."""
    spans: list[LandmarkSpan] = []
    current: LandmarkSpan | None = None
    for idx, (word, tag) in enumerate(zip(words, tags, strict=True)):
        if tag == "B-LANDMARK":
            if current is not None:
                spans.append(current)
            current = {"text": word, "start_token": idx, "end_token": idx + 1}
        elif tag == "I-LANDMARK" and current is not None:
            current["text"] = f"{current['text']} {word}"
            current["end_token"] = idx + 1
        else:
            if current is not None:
                spans.append(current)
                current = None
    if current is not None:
        spans.append(current)
    return spans


# Words that usually come right before a landmark in Lebanese directions.
CUES = {
    # English
    "near", "next", "after", "before", "behind", "opposite", "facing", "beside", "past", "by",
    # Arabizi
    "jamb", "janb", "ba3d", "b3d", "abel", "2abel", "2abl", "wara", "2eddem", "2oddem", "3and", "3end",
    "7ad", "7add", "mfabil", "m2abil", "2bel",
    # Arabic
    "قرب", "بعد", "قبل", "جنب", "حد", "مقابل", "خلف", "وراء", "ورا", "عند", "قدام",
}
# Words skipped between a cue and the landmark ("next TO the", "ba3d EL").
FILLERS = {"to", "the", "of", "from", "a", "el", "l", "al", "il", "la", "3al", "3a", "min", "mn", "ال"}
# Words that end a landmark phrase.
STOPS = {
    "and", "then", "w", "wa", "ba3den", "second", "first", "third", "right", "left", "floor", "street",
    "building", "tabe2", "yamin", "shmel", "share3", "bineye", "و", "ثم", "يمين", "شمال", "الطابق", "البناية",
}
MAX_CUE_PHRASE = 4  # words, not counting apostrophes ("Abu Ali's bakery")


class MockLandmarkNERPredictor(LandmarkNER):
    """Development stand-in for the NER model. Returns the model's exact output shape.

    Tags landmarks two ways, like a trained model would find them:
    1. phrases that match the development gazetteer (Mar Elias church, AUB, Sassine...);
    2. short phrases right after a cue word ("next to Abu Ali bakery", "jamb el dekkene").

    ``delay_seconds`` makes each call slow on purpose, to try the frontend's loading state.
    """

    simulated = True

    def __init__(self, delay_seconds: float = 0.0, resolver: MockLandmarkResolver | None = None) -> None:
        self.delay_seconds = max(0.0, float(delay_seconds))
        self.resolver = resolver or MockLandmarkResolver()

    def predict(self, text: str) -> NerPrediction:
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        matches = list(TOKEN_RE.finditer(text))
        words = [m.group() for m in matches]
        if not words:
            return {"text": text, "tokens": [], "tags": [], "landmarks": []}

        tags = ["O"] * len(words)

        # 1. Gazetteer matches (character ranges -> token ranges)
        for candidate in self.resolver.resolve(text).candidates:
            start = text.find(candidate.matched_text)
            if start < 0:
                continue
            end = start + len(candidate.matched_text)
            inside = [i for i, m in enumerate(matches) if m.start() >= start and m.end() <= end]
            self._tag(tags, inside)

        # 2. Cue-word phrases ("next to Abu Ali's bakery")
        lowered = [w.lower() for w in words]
        i = 0
        while i < len(words):
            if lowered[i] in CUES:
                j = i + 1
                if lowered[i] == "next" and j < len(words) and lowered[j] == "to":
                    j += 1
                while j < len(words) and lowered[j] in FILLERS:
                    j += 1
                phrase, counted = [], 0
                while j < len(words) and counted < MAX_CUE_PHRASE and lowered[j] not in STOPS and lowered[j] not in CUES:
                    if words[j] in "'’":
                        if not phrase:
                            break
                    elif not words[j][0].isalnum():
                        break  # punctuation ends the phrase
                    else:
                        counted += 1
                    phrase.append(j)
                    j += 1
                while phrase and words[phrase[-1]] in "'’":
                    phrase.pop()
                if phrase and all(tags[k] == "O" for k in phrase):
                    self._tag(tags, phrase)
                i = j
            else:
                i += 1

        return {"text": text, "tokens": words, "tags": tags, "landmarks": extract_spans(words, tags)}

    @staticmethod
    def _tag(tags: list[str], indices: list[int]) -> None:
        if not indices or any(tags[k] != "O" for k in indices):
            return
        tags[indices[0]] = "B-LANDMARK"
        for k in indices[1:]:
            tags[k] = "I-LANDMARK"


def token_char_ranges(text: str, tokens: list[str]) -> list[tuple[int, int]]:
    """Character range of each token in ``text`` (the predictor only returns token indices)."""
    ranges, cursor = [], 0
    for token in tokens:
        start = text.find(token, cursor)
        if start < 0:
            start = cursor
        ranges.append((start, start + len(token)))
        cursor = start + len(token)
    return ranges


def primary_landmark(prediction: NerPrediction, resolution: Resolution) -> dict | None:
    """Pick the landmark the driver should navigate to.

    Rule: the first landmark in the text that the resolver could place on the map
    (Lebanese directions start from the main landmark: "ba3d el kenise, tene share3...").
    If none of them is on the map, the first landmark mentioned, with no map match.
    Returns the span plus character offsets and the matching candidate id, or None.
    """
    spans = prediction.get("landmarks") or []
    if not spans:
        return None
    ranges = token_char_ranges(prediction["text"], prediction["tokens"])
    located = []
    for candidate in resolution.candidates:
        start = resolution.text.find(candidate.matched_text)
        if start >= 0:
            located.append((start, start + len(candidate.matched_text), candidate.landmark.id))

    def describe(span, landmark_id):
        start = ranges[span["start_token"]][0]
        end = ranges[span["end_token"] - 1][1]
        return {**span, "start": start, "end": end, "text": prediction["text"][start:end], "landmark_id": landmark_id}

    for span in spans:
        start = ranges[span["start_token"]][0]
        end = ranges[span["end_token"] - 1][1]
        for c_start, c_end, landmark_id in located:
            if c_start < end and start < c_end:  # the two ranges overlap
                return describe(span, landmark_id)
    return describe(spans[0], None)
