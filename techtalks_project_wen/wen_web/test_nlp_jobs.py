"""Background NER jobs: the mock, the NLP service backend and the job endpoints the browser polls."""

import io
import json
import time
from unittest import mock

from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from wen_web.context_processors import wen
from wen_web.services import get_ner_jobs, get_ner_predictor, get_resolver, nlp_jobs
from wen_web.services.nlp import (
    TOKEN_RE,
    HttpLandmarkNERPredictor,
    MockLandmarkNERPredictor,
)
from wen_web.services.nlp_jobs import (
    Job,
    MockNerJobs,
    PredictorJobs,
    read_job,
    sign_job,
)

TEXT = "ba3d Mar Elias church, tene share3 3al yamin"
URLOPEN = "wen_web.services.nlp.urllib.request.urlopen"


def real_prediction(text=TEXT):
    """What the NLP service (wen_nlp LandmarkNERPredictor) answers: same tokens, one landmark."""
    tokens = TOKEN_RE.findall(text)
    tags = ["O"] * len(tokens)
    tags[1:4] = ["B-LANDMARK", "I-LANDMARK", "I-LANDMARK"]
    return {
        "text": text,
        "tokens": tokens,
        "tags": tags,
        "landmarks": [{"text": "Mar Elias church", "start_token": 1, "end_token": 4}],
    }


def service_reply(payload):
    """What urlopen() returns when the NLP service answers ``payload``."""
    return io.BytesIO(json.dumps(payload).encode())


class JobTokenTests(SimpleTestCase):
    def test_round_trip(self):
        job = Job(backend="mock", ref="abc", text=TEXT, started_at=1_800_000_000.5)
        self.assertEqual(read_job(sign_job(job)), job)

    def test_arabic_text_survives(self):
        job = Job(backend="mock", ref="", text="بعد كنيسة مار الياس، تاني شارع", started_at=time.time())
        self.assertEqual(read_job(sign_job(job)).text, job.text)

    def test_rejects_changed_empty_and_oversized_tokens(self):
        token = sign_job(Job("mock", "", TEXT, time.time()))
        self.assertIsNone(read_job(token[:-2] + "xx"))
        self.assertIsNone(read_job(""))
        self.assertIsNone(read_job("a" * 9000))

    def test_rejects_expired_tokens(self):
        token = sign_job(Job("mock", "", TEXT, time.time()))
        with mock.patch.object(nlp_jobs, "JOB_MAX_AGE", -1):
            self.assertIsNone(read_job(token))

    def test_rejects_tokens_signed_for_something_else(self):
        self.assertIsNone(read_job(signing.dumps({"b": "mock"}, salt=nlp_jobs.JOB_SALT)))
        self.assertIsNone(read_job(signing.dumps({"b": "mock", "r": "", "x": TEXT, "t": 1}, salt="other")))

    def test_job_age_is_never_negative(self):
        self.assertEqual(Job("mock", "", TEXT, time.time() + 60).age, 0.0)


class MockNerJobsTests(SimpleTestCase):
    def test_without_delay_the_job_is_done_at_once(self):
        jobs = MockNerJobs()
        self.assertEqual(jobs.submit(TEXT), "")
        state = jobs.poll(Job("mock", "", TEXT, time.time()))
        self.assertEqual(state.status, "done")
        self.assertEqual(state.prediction, MockLandmarkNERPredictor().predict(TEXT))

    def test_with_a_delay_it_is_queued_then_running_then_done(self):
        jobs = MockNerJobs(delay_seconds=3)
        now = time.time()
        self.assertEqual(jobs.poll(Job("mock", "", TEXT, now)).status, "queued")
        self.assertEqual(jobs.poll(Job("mock", "", TEXT, now - 1)).status, "running")
        done = jobs.poll(Job("mock", "", TEXT, now - 3.1))
        self.assertEqual(done.status, "done")
        self.assertTrue(done.prediction["landmarks"])

    def test_negative_delay_counts_as_none(self):
        self.assertEqual(MockNerJobs(delay_seconds=-2).delay_seconds, 0.0)


class PredictorJobsTests(SimpleTestCase):
    def test_the_first_poll_asks_the_predictor(self):
        jobs = PredictorJobs(MockLandmarkNERPredictor())
        self.assertEqual((jobs.submit(TEXT), jobs.first_status, jobs.cheap_poll), ("", "running", False))
        state = jobs.poll(Job("http", "", TEXT, time.time()))
        self.assertEqual(state.status, "done")
        self.assertEqual(state.prediction, MockLandmarkNERPredictor().predict(TEXT))

    def test_simulated_follows_the_predictor(self):
        self.assertTrue(PredictorJobs(MockLandmarkNERPredictor()).simulated)
        self.assertFalse(PredictorJobs(HttpLandmarkNERPredictor("http://nlp:8001/predict")).simulated)


class NerBackendFactoryTests(SimpleTestCase):
    def setUp(self):
        get_ner_jobs.cache_clear()
        get_ner_predictor.cache_clear()
        self.addCleanup(get_ner_jobs.cache_clear)
        self.addCleanup(get_ner_predictor.cache_clear)

    @override_settings(WEN_NLP_BACKEND="mock", WEN_MOCK_NLP_DELAY=1.5)
    def test_mock(self):
        jobs = get_ner_jobs()
        self.assertIsInstance(jobs, MockNerJobs)
        self.assertEqual(jobs.delay_seconds, 1.5)

    @override_settings(WEN_NLP_BACKEND="http", WEN_NLP_URL="http://nlp:8001/predict", WEN_NLP_TIMEOUT=2)
    def test_http_wraps_the_nlp_service_client(self):
        jobs = get_ner_jobs()
        self.assertIsInstance(jobs, PredictorJobs)
        self.assertIs(jobs.predictor, get_ner_predictor())
        self.assertIsInstance(jobs.predictor, HttpLandmarkNERPredictor)

    @override_settings(WEN_NLP_BACKEND="gpt")
    def test_unknown_backend(self):
        with self.assertRaises(ImproperlyConfigured):
            get_ner_jobs()


class JobEndpointMixin:
    def setUp(self):
        super().setUp()
        for cached in (get_ner_jobs, get_ner_predictor, get_resolver):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        self.start_url = reverse("web:resolve_job_start")
        self.status_url = reverse("web:resolve_job_status")

    def post(self, url, data):
        body = data if isinstance(data, str) else json.dumps(data)
        return self.client.post(url, body, content_type="application/json")

    def status_of(self, job):
        return self.post(self.status_url, {"job": sign_job(job)})


@override_settings(WEN_SERVICE_BACKEND="mock", WEN_RESOLVER_BACKEND="mock", WEN_NLP_BACKEND="mock",
                   WEN_MOCK_NLP_DELAY=0)
class MockJobEndpointTests(JobEndpointMixin, TestCase):
    def test_without_delay_the_result_comes_back_at_once(self):
        response = self.post(self.start_url, {"text": TEXT})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "done")
        result = data["result"]
        self.assertEqual(result["nlp"]["tokens"], TOKEN_RE.findall(TEXT))
        self.assertTrue(result["nlp"]["simulated"])
        self.assertIsNone(result["nlp_error"])
        self.assertEqual(result["primary_landmark"]["landmark_id"], "mar-elias-church")
        self.assertEqual(result["candidates"][0]["landmark"]["id"], "mar-elias-church")

    @override_settings(WEN_MOCK_NLP_DELAY=3)
    def test_with_a_delay_the_browser_polls_until_done(self):
        response = self.post(self.start_url, {"text": TEXT})
        self.assertEqual(response.status_code, 202)
        data = response.json()
        self.assertEqual(data["status"], "queued")
        self.assertEqual(data["poll_after_ms"], 400)
        job = read_job(data["job"])
        self.assertEqual((job.backend, job.text), ("mock", TEXT))

        self.assertEqual(self.post(self.status_url, {"job": data["job"]}).json(), {"status": "queued"})
        running = self.status_of(Job("mock", "", TEXT, time.time() - 1))
        self.assertEqual((running.status_code, running.json()), (202, {"status": "running"}))
        done = self.status_of(Job("mock", "", TEXT, time.time() - 3.5))
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json()["result"]["primary_landmark"]["text"], "Mar Elias church")

    def test_start_validates_the_text(self):
        self.assertEqual(self.post(self.start_url, "{nope").status_code, 400)
        self.assertEqual(self.post(self.start_url, "[1, 2]").status_code, 400)
        self.assertEqual(self.post(self.start_url, {"text": "abc"}).json(), {"error": "too_short"})
        self.assertEqual(self.post(self.start_url, {"text": "x" * 1001}).json(), {"error": "too_long"})
        self.assertEqual(self.client.get(self.start_url).status_code, 405)

    def test_status_rejects_bad_jobs(self):
        self.assertEqual(self.post(self.status_url, "{nope").status_code, 400)
        missing = self.post(self.status_url, {"job": "made-up"})
        self.assertEqual((missing.status_code, missing.json()), (404, {"error": "job_not_found"}))
        other_backend = self.status_of(Job("http", "", TEXT, time.time()))
        self.assertEqual(other_backend.status_code, 404)
        self.assertEqual(self.client.get(self.status_url).status_code, 405)

    def test_endpoints_are_csrf_protected(self):
        client = self.client_class(enforce_csrf_checks=True)
        response = client.post(self.start_url, json.dumps({"text": TEXT}), content_type="application/json")
        self.assertEqual(response.status_code, 403)

    def test_the_page_config_has_the_job_urls(self):
        request = RequestFactory().get("/")
        config = wen(request)["wen_js_config"]
        self.assertEqual(config["resolveJobUrl"], self.start_url)
        self.assertEqual(config["resolveJobStatusUrl"], self.status_url)


@override_settings(WEN_SERVICE_BACKEND="mock", WEN_RESOLVER_BACKEND="mock", WEN_NLP_BACKEND="http",
                   WEN_NLP_URL="http://nlp:8001/predict", WEN_NLP_TIMEOUT=2)
class HttpJobEndpointTests(JobEndpointMixin, TestCase):
    def test_starting_never_calls_the_service_and_the_first_poll_does(self):
        with mock.patch(URLOPEN, return_value=service_reply(real_prediction())) as urlopen:
            response = self.post(self.start_url, {"text": TEXT})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["status"], "running")
            self.assertEqual(urlopen.call_count, 0)

            done = self.post(self.status_url, {"job": response.json()["job"]})
            self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(done.status_code, 200)
        result = done.json()["result"]
        self.assertFalse(result["nlp"]["simulated"])
        self.assertIsNone(result["nlp_error"])
        self.assertEqual(result["nlp"]["landmarks"], real_prediction()["landmarks"])
        self.assertEqual(result["primary_landmark"]["landmark_id"], "mar-elias-church")
        self.assertEqual(urlopen.call_args.args[0].full_url, "http://nlp:8001/predict")

    def test_service_down_still_gives_map_matches(self):
        with mock.patch(URLOPEN, side_effect=OSError("connection refused")), \
                self.assertLogs("wen_web.services.nlp", "WARNING"):
            response = self.status_of(Job("http", "", TEXT, time.time()))
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        self.assertEqual(result["nlp_error"], "unavailable")
        self.assertEqual(result["nlp"]["landmarks"], [])
        self.assertIsNone(result["primary_landmark"])
        self.assertTrue(result["candidates"])

    def test_the_one_request_endpoint_reports_a_down_service_too(self):
        with mock.patch(URLOPEN, side_effect=OSError("down")), self.assertLogs("wen_web.services.nlp", "WARNING"):
            response = self.post(reverse("web:resolve_api"), {"text": TEXT})
        self.assertEqual(response.json()["nlp_error"], "unavailable")
