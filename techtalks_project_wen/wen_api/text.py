"""One shared way to normalise place names.

Used when landmarks are imported AND when a description is searched.
If the two sides normalise differently, matches silently fail.
"""

from wen_web.services.mock_resolver import (
    tokenize,  # Arabic folding + Arabizi spelling rules
)


def normalize_phrase(text: str) -> str:
    return " ".join(token for token, _start, _end in tokenize(text))