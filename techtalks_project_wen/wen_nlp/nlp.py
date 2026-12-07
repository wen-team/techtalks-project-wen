import pathlib
import re
import unicodedata
from dataclasses import dataclass

import pandas as pd
from rapidfuzz import fuzz, process


@dataclass
class Entity:
    """
    Data class representing an entity result when extracting named entities using an NER model.
    """

    text: str
    start: int
    end: int
    norm: str
    lang: str


script_path = pathlib.Path(__file__).parent
landmarks = pd.read_csv(f"{script_path}/landmarks.csv")
landmark_names = landmarks["name"]

AR_TO_LAT = {
    "ا": "a",
    "أ": "a",
    "إ": "a",
    "آ": "a",
    "ب": "b",
    "ت": "t",
    "ث": "th",
    "ج": "j",
    "ح": "7",
    "خ": "5",
    "د": "d",
    "ذ": "dh",
    "ر": "r",
    "ز": "z",
    "س": "s",
    "ش": "sh",
    "ص": "s",
    "ض": "d",
    "ط": "6",
    "ظ": "z",
    "ع": "3",
    "غ": "8",
    "ف": "f",
    "ق": "9",
    "ك": "k",
    "ل": "l",
    "م": "m",
    "ن": "n",
    "ه": "h",
    "و": "w",
    "ي": "y",
    "ى": "a",
    "ة": "a",
    "ء": "2",
    "ؤ": "2",
    "ئ": "2",
}

# Ordered: multi-char digraphs first, then single digits / letters.
SKELETON_RULES = [
    ("ch", "x"),
    ("sh", "x"),
    ("kh", "h"),
    ("gh", "g"),
    ("dh", "d"),
    ("th", "t"),
    ("j", "g"),
    ("q", "k"),
    ("9", "k"),
    ("7", "h"),
    ("5", "h"),
    ("6", "t"),
    ("8", "g"),
    ("3", ""),
    ("2", ""),
    ("'", ""),
    ("’", ""),
]

ARZ_HINTS = {
    "shu",
    "bdi",
    "wen",
    "mn",
    "l",
    "la",
    "3al",
    "3end",
    "ba3d",
    "ba3den",
    "w",
    "2oddam",
    "el",
    "ya",
}

# get one or more letters/digits, then zero or more of (apostrophe + one or more letters/digits).
TOKEN_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
ARABIZI_DIGITS_RE = re.compile(r"[23567789]")


def transliterate_to_english(s: str) -> str:
    """
    :param s: The arabic str to be transliterated to english
    """
    return "".join([AR_TO_LAT[c] if AR_TO_LAT.get(c) else c for c in s])


def translate_to_english(s: str):
    # might not be needed if photon search can handle mixed languages
    ...


def extract_landmarks_basic(
    entities: list[Entity], candidates: pd.Series[str], threshold=0.8
):
    """
    extracts landmark entities that match (fuzzy) the landmarks provided, assuming the landmark is one word only
    NER will be used later to extract full entities later.
    """

    token_results = []
    for entity in entities:
        candidate = process.extractOne(
            entity.text, candidates, scorer=fuzz.token_set_ratio
        )
        if candidate[1] >= threshold:
            token_results += candidate[0]
    return token_results


def strip_diacritics(s: str) -> str:
    # removes and normalizes hidden spaces and other hidden characters
    word = unicodedata.normalize("NFKC", s).lower()
    return "".join([c for c in word if not unicodedata.combining(c)])


def to_skeleton(text: str) -> str:
    """Lossy phonetic key: maps Arabic script and Arabizi onto the same consonant skeleton."""
    s = strip_diacritics(text).lower()
    s = "".join(AR_TO_LAT.get(ch, ch) for ch in s)
    for src, dst in SKELETON_RULES:
        s = s.replace(src, dst)
    # drop vowels (Arabizi is vowel-inconsistent)
    s = re.sub(r"[aeiou]", "", s)
    s = re.sub(r"[^a-z]", "", s)  # drop spaces and punctuation
    # collapse doubled letters ( i.e keefak -> kefak)
    s = re.sub(r"(.)\1+", r"\1", s)
    return s


def tag_lang(tok: str) -> str:
    low = tok.lower()
    if ARABIC_RE.search(tok):
        return "ar"
    if ARABIZI_DIGITS_RE.search(low) or low in ARZ_HINTS:
        return "ar-Latn"
    return "en"  # resolved later by context or the model


def tokenize(sentence: str) -> list[Entity]:
    out = []
    for m in TOKEN_RE.finditer(sentence):
        t = m.group(0)
        out.append(
            Entity(t, m.start(), m.end(), strip_diacritics(t).lower(), tag_lang(t))
        )
    return out
