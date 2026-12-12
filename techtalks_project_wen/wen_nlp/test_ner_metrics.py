"""Entity-level NER scores (pure Python, runs in CI without torch)."""
from unittest import TestCase

from wen_nlp.ner_metrics import bio_spans, entity_scores, span_text

BEG, INS, OUT = "B-LANDMARK", "I-LANDMARK", "O"


class BioSpansTests(TestCase):
    def test_spans(self):
        self.assertEqual(bio_spans([OUT, BEG, INS, INS, OUT, BEG]), [(1, 4), (5, 6)])

    def test_two_landmarks_side_by_side(self):
        self.assertEqual(bio_spans([BEG, INS, BEG]), [(0, 2), (2, 3)])

    def test_stray_inside_tag_starts_a_landmark(self):
        self.assertEqual(bio_spans([OUT, INS, INS]), [(1, 3)])

    def test_span_text(self):
        tokens = ["2eddem", "Habtoor", "Grand", "Hotel"]
        self.assertEqual(span_text(tokens, [OUT, BEG, INS, INS]), ["Habtoor Grand Hotel"])


class EntityScoresTests(TestCase):
    def test_partial_landmark_counts_as_wrong(self):
        # token-level scoring would give 2/3 here; the resolver needs the whole name
        scores = entity_scores([[OUT, BEG, INS, INS]], [[OUT, BEG, INS, OUT]])
        self.assertEqual((scores["precision"], scores["recall"], scores["f1"]), (0.0, 0.0, 0.0))
        self.assertEqual(scores["exact_match"], 0.0)

    def test_perfect(self):
        gold = [[OUT, BEG, INS], [BEG, OUT, OUT]]
        self.assertEqual(entity_scores(gold, gold),
                         {"precision": 1.0, "recall": 1.0, "f1": 1.0, "exact_match": 1.0})

    def test_mixed(self):
        gold = [[BEG, INS, OUT], [OUT, BEG, OUT]]
        pred = [[BEG, INS, OUT], [OUT, OUT, OUT]]  # first right, second missed
        scores = entity_scores(gold, pred)
        self.assertEqual(scores["precision"], 1.0)
        self.assertEqual(scores["recall"], 0.5)
        self.assertAlmostEqual(scores["f1"], 2 / 3)
        self.assertEqual(scores["exact_match"], 0.5)

    def test_no_landmarks_at_all(self):
        self.assertEqual(entity_scores([[OUT, OUT]], [[OUT, OUT]])["exact_match"], 1.0)
