"""Landmark NER (named-entity recognition) for the frontend.

The NLP lane's model lives in ``wen_nlp/ner_inference.py``.
``LandmarkNERPredictor.predict(text)`` returns a plain dictionary::

    {
        "text": "ba3d Mar Elias church, tene share3",
        "tokens": ["ba3d", "Mar", "Elias", "church", ",", "tene", "share3"],
        "tags":   ["O", "B-LANDMARK", "I-LANDMARK", "I-LANDMARK", "O", "O", "O"],
        "landmarks": [{"text": "Mar Elias church", "start_token": 1, "end_token": 4}],
    }

``MockLandmarkNERPredictor`` returns the *same dictionary* so the UI and the resolver
work without the model. ``HttpLandmarkNERPredictor`` calls the real model in the NLP
service (``wen_nlp/service.py``, ``WEN_NLP_BACKEND=http``). The browser reaches either
one through a background job: see ``nlp_jobs.py``.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TypedDict
from urllib.parse import urlparse

from .mock_resolver import MockLandmarkResolver
from .types import Candidate, Resolution

log = logging.getLogger(__name__)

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

MAX_NER_TOKENS = 2000


def clean_prediction(text: str, data: object) -> NerPrediction | None:
    """Check an answer from the NLP service. Returns None if it is not usable.

    Only ``tokens`` and ``tags`` are used. The spans are rebuilt from the tags here, so a
    wrong or malicious answer can never hand us token positions that do not exist.
    """
    if not isinstance(data, dict):
        return None
    tokens, tags = data.get("tokens"), data.get("tags")
    if not isinstance(tokens, list) or not isinstance(tags, list):
        return None
    if len(tokens) != len(tags) or len(tokens) > MAX_NER_TOKENS:
        return None
    if not all(isinstance(token, str) for token in tokens) or any(tag not in LABELS for tag in tags):
        return None
    return {"text": text, "tokens": tokens, "tags": tags, "landmarks": extract_spans(tokens, tags)}


class HttpLandmarkNERPredictor(LandmarkNER):
    """Asks the NLP service (wen_nlp/service.py) which words of a description name a landmark.

    It never raises and never makes the user wait long. If the service is slow, down or
    answers nonsense, the result is "no landmarks found", and the resolver still works on
    its own. After a failure it stops asking for ``RETRY_AFTER_SECONDS``.
    """

    simulated = False
    RETRY_AFTER_SECONDS = 30

    def __init__(self, url: str, timeout: float = 3.0) -> None:
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError(f"WEN_NLP_URL must start with http:// or https://, got {url!r}")
        self.url = url
        self.timeout = float(timeout)
        self._down_until = 0.0

    def predict(self, text: str) -> NerPrediction:
        nothing: NerPrediction = {"text": text, "tokens": [], "tags": [], "landmarks": []}
        if time.monotonic() < self._down_until:
            return nothing
        request = urllib.request.Request(
            self.url,
            data=json.dumps({"text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # nosec B310
                data = json.load(response)
        except (OSError, ValueError) as exc:  # unreachable, timeout, bad HTTP status, bad JSON
            log.warning("NLP service failed: %s", exc)
            self._down_until = time.monotonic() + self.RETRY_AFTER_SECONDS
            return nothing
        prediction = clean_prediction(text, data)
        if prediction is None:
            log.warning("NLP service sent an unusable answer")
            self._down_until = time.monotonic() + self.RETRY_AFTER_SECONDS
            return nothing
        return prediction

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


def primary_landmark(
    prediction: NerPrediction,
    resolution: Resolution,
    find: Callable[[str], Candidate | None] | None = None,
) -> dict | None:
    """Pick the landmark the driver should navigate to.

    Rule: the first landmark in the text that can be placed on the map
    (Lebanese directions start from the main landmark: "ba3d el kenise, tene share3...").
    Each NER span is first looked up on its own with ``find`` (the resolver's
    resolve_mention: it also weighs the area and category written in the text), then
    matched against the full-text resolution. If none is on the map, the first landmark
    mentioned, with no map match.
    Returns the span plus character offsets and the matching candidate id, or None.
    """
    spans = prediction.get("landmarks") or []
    if not spans:
        return None
    ranges = token_char_ranges(prediction["text"], prediction["tokens"])

    def describe(span, landmark_id):
        start = ranges[span["start_token"]][0]
        end = ranges[span["end_token"] - 1][1]
        return {**span, "start": start, "end": end, "text": prediction["text"][start:end], "landmark_id": landmark_id}

    if find is not None:
        for span in spans:
            found = find(describe(span, None)["text"])
            if found is not None:
                return describe(span, found.landmark.id)
    for span in spans:
        start, end = describe(span, None)["start"], describe(span, None)["end"]
        for c_start, c_end, landmark_id in candidate_ranges(resolution):
            if c_start < end and start < c_end:  # the two ranges overlap
                return describe(span, landmark_id)
    return describe(spans[0], None)


def candidate_ranges(resolution: Resolution) -> list[tuple[int, int, str]]:
    """(start, end, landmark id) of each full-text candidate in the text."""
    located = []
    for candidate in resolution.candidates:
        start = resolution.text.find(candidate.matched_text)
        if start >= 0:
            located.append((start, start + len(candidate.matched_text), candidate.landmark.id))
    return located


def span_char_ranges(prediction: NerPrediction) -> list[tuple[int, int]]:
    """(start, end) in the text of each landmark the NER found."""
    ranges = token_char_ranges(prediction["text"], prediction["tokens"])
    return [(ranges[s["start_token"]][0], ranges[s["end_token"] - 1][1]) for s in prediction.get("landmarks") or []]
