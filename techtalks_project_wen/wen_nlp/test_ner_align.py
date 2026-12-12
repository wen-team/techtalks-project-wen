"""The label goes on the first real piece of each word, never on a bare space mark."""
from unittest import TestCase

from wen_nlp.ner_align import aligned_labels, label_positions


class LabelPositionsTests(TestCase):
    def test_skips_a_bare_space_piece(self):
        pieces = ["[CLS]", "▁", "Bar", "bar", "▁snack", "[SEP]"]
        word_ids = [None, 0, 0, 0, 1, None]
        self.assertEqual(label_positions(pieces, word_ids), {0: 2, 1: 4})

    def test_normal_words_use_their_first_piece(self):
        pieces = ["[CLS]", "▁7ad", "▁Spin", "neys", "[SEP]"]
        word_ids = [None, 0, 1, 1, None]
        self.assertEqual(label_positions(pieces, word_ids), {0: 1, 1: 2})

    def test_word_that_is_only_a_space_mark_keeps_it(self):
        self.assertEqual(label_positions(["▁"], [0]), {0: 0})

    def test_aligned_labels(self):
        pieces = ["[CLS]", "▁", "Bar", "bar", "▁snack", "[SEP]"]
        word_ids = [None, 0, 0, 0, 1, None]
        self.assertEqual(aligned_labels(pieces, word_ids, [1, 2]), [-100, -100, 1, -100, 2, -100])
