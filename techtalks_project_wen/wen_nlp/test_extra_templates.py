"""The synthetic templates must not copy sentences from the dev/test sets (pure Python, runs in CI)."""
import csv
import json
import re
from pathlib import Path
from unittest import TestCase

HERE = Path(__file__).parent
SLOT = re.compile(r"\{\{[^}]*\}\}|<<\w+>>")
MAX_SHARED_WORDS = 3  # four or more words in a row shared with dev/test = copied


def words(text):
    return re.findall(r"\w+|[^\w\s]", text.lower())


def ngrams(tokens, n):
    return {tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)}


class ExtraTemplatesTests(TestCase):
    def test_extra_templates_do_not_copy_eval_data(self):
        n = MAX_SHARED_WORDS + 1
        eval_ngrams = set()
        for name in ["ner_dev.csv", "ner_test.csv"]:
            with open(HERE / name, encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    eval_ngrams |= ngrams([t.lower() for t in json.loads(row["tokens"])], n)

        copied = []
        for line in (HERE / "ner_extra_templates.txt").read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            for chunk in SLOT.split(line):  # only the fixed words, not the slots
                shared = ngrams(words(chunk), n) & eval_ngrams
                if shared:
                    copied.append((line, sorted(" ".join(g) for g in shared)))
        self.assertEqual(copied, [], "templates share 4+ words in a row with dev/test")
