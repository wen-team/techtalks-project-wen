import io
import json
from unittest import mock

from django.test import SimpleTestCase, override_settings

from wen_web.services import get_ner_predictor, get_resolver
from wen_web.services.nlp import HttpLandmarkNERPredictor
from wen_web.views.public import resolve_payload

URL = "http://nlp:8001/predict"
TEXT = "ba3d Mar Elias church"
GOOD = {
    "text": TEXT,
    "tokens": ["ba3d", "Mar", "Elias", "church"],
    "tags": ["O", "B-LANDMARK", "I-LANDMARK", "I-LANDMARK"],
    "landmarks": [{"text": "Mar Elias church", "start_token": 1, "end_token": 4}],
}


def answer(payload):
    """What urlopen() returns for a service that replies with ``payload``."""
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return io.BytesIO(body)


class HttpPredictorTests(SimpleTestCase):
    def predict(self, reply=None, error=None, predictor=None):
        predictor = predictor or HttpLandmarkNERPredictor(URL, timeout=2)
        target = "wen_web.services.nlp.urllib.request.urlopen"
        with mock.patch(target, side_effect=error, return_value=reply) as urlopen:
            result = predictor.predict(TEXT)
        return result, urlopen, predictor

    def test_returns_what_the_service_found(self):
        result, urlopen, predictor = self.predict(reply=answer(GOOD))
        self.assertEqual(result, GOOD)
        self.assertFalse(predictor.simulated)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, URL)
        self.assertEqual(json.loads(request.data), {"text": TEXT})
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 2)

    def test_span_positions_come_from_the_tags_not_from_the_service(self):
        lying = {**GOOD, "landmarks": [{"text": "x", "start_token": 99, "end_token": 120}]}
        result, _, _ = self.predict(reply=answer(lying))
        self.assertEqual(result["landmarks"], GOOD["landmarks"])

    def test_unusable_answers_mean_no_landmarks(self):
        bad_answers = {
            "not json": b"<html>502</html>",
            "not an object": ["a"],
            "missing tags": {"tokens": ["a"]},
            "different lengths": {"tokens": ["a", "b"], "tags": ["O"]},
            "unknown tag": {"tokens": ["a"], "tags": ["B-PERSON"]},
            "token not text": {"tokens": [1], "tags": ["O"]},
            "far too long": {"tokens": ["a"] * 2001, "tags": ["O"] * 2001},
        }
        for name, payload in bad_answers.items():
            with self.subTest(name):
                result, _, _ = self.predict(reply=answer(payload))
                self.assertEqual(result, {"text": TEXT, "tokens": [], "tags": [], "landmarks": []})

    def test_a_failing_service_is_not_asked_again_for_a_while(self):
        result, urlopen, predictor = self.predict(error=OSError("connection refused"))
        self.assertEqual(result["landmarks"], [])
        self.assertEqual(urlopen.call_count, 1)

        _, urlopen, _ = self.predict(reply=answer(GOOD), predictor=predictor)
        self.assertEqual(urlopen.call_count, 0)  # still resting

        predictor._down_until = 0.0  # the rest is over
        result, urlopen, _ = self.predict(reply=answer(GOOD), predictor=predictor)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(result, GOOD)

    def test_only_web_addresses_are_accepted(self):
        with self.assertRaises(ValueError):
            HttpLandmarkNERPredictor("file:///etc/passwd")


@override_settings(
    WEN_SERVICE_BACKEND="mock",
    WEN_REPOSITORY_BACKEND="mock",
    WEN_RESOLVER_BACKEND="mock",
    WEN_NLP_BACKEND="http",
    WEN_NLP_URL=URL,
    WEN_NLP_TIMEOUT=2,
)
class HttpBackendTests(SimpleTestCase):
    def setUp(self):
        for cached in (get_resolver, get_ner_predictor):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)

    def test_the_http_backend_is_selected_by_settings(self):
        predictor = get_ner_predictor()
        self.assertIsInstance(predictor, HttpLandmarkNERPredictor)
        self.assertEqual((predictor.url, predictor.timeout), (URL, 2.0))

    def test_resolving_still_works_when_the_nlp_service_is_down(self):
        with mock.patch("wen_web.services.nlp.urllib.request.urlopen", side_effect=OSError("down")):
            payload = resolve_payload("near AUB main gate")
        self.assertTrue(payload["candidates"])  # the resolver found it without the NER
        self.assertEqual(payload["nlp"]["landmarks"], [])
        self.assertFalse(payload["nlp"]["simulated"])
        self.assertIsNone(payload["primary_landmark"])
        