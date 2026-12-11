"""Background NER jobs: the mock, the NLP API client and the job endpoints the browser polls."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from wen_web.context_processors import wen
from wen_web.services import get_ner_jobs, get_ner_predictor, get_resolver, nlp_jobs
from wen_web.services.nlp import TOKEN_RE, MockLandmarkNERPredictor
from wen_web.services.nlp_jobs import (
    HttpNerJobs,
    Job,
    MockNerJobs,
    NlpUnavailable,
    clean_prediction,
    read_job,
    sign_job,
)

TEXT = "ba3d Mar Elias church, tene share3 3al yamin"


def real_prediction(text=TEXT):
    """What wen_nlp's LandmarkNERPredictor would answer: same tokens, one landmark."""
    tokens = TOKEN_RE.findall(text)
    tags = ["O"] * len(tokens)
    tags[1:4] = ["B-LANDMARK", "I-LANDMARK", "I-LANDMARK"]
    return {
        "text": text,
        "tokens": tokens,
        "tags": tags,
        "landmarks": [{"text": "Mar Elias church", "start_token": 1, "end_token": 4}],
    }


class FakeNlpApi(BaseHTTPRequestHandler):
    """Stands in for the NLP lane's API, following the contract in wen_web/README.md."""

    def log_message(self, *args):  # keep test output clean
        pass

    def _send(self, status, body):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up first (the timeout test)

    def do_POST(self):
        api = self.server.api
        length = int(self.headers.get("Content-Length", 0))
        api["requests"].append(("POST", self.path, dict(self.headers), json.loads(self.rfile.read(length) or b"{}")))
        status, body = api["submit"]
        self._send(status, body)

    def do_GET(self):
        api = self.server.api
        api["requests"].append(("GET", self.path, dict(self.headers), None))
        if api.get("sleep"):
            time.sleep(api["sleep"])
        replies = api["poll"]
        status, body = replies.pop(0) if len(replies) > 1 else replies[0]
        self._send(status, body)


class FakeApiMixin:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeNlpApi)
        cls.api_url = f"http://127.0.0.1:{cls.httpd.server_port}/api/nlp"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.api = {
            "requests": [],
            "submit": (202, {"job_id": "job-1", "status": "queued"}),
            "poll": [(200, {"status": "running", "result": None, "error": None})],
        }
        self.httpd.api = self.api

    def closed_port_url(self):
        probe = ThreadingHTTPServer(("127.0.0.1", 0), FakeNlpApi)
        port = probe.server_port
        probe.server_close()
        return f"http://127.0.0.1:{port}/api/nlp"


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


class CleanPredictionTests(SimpleTestCase):
    def test_accepts_the_models_output(self):
        self.assertEqual(clean_prediction(real_prediction(), TEXT), real_prediction())

    def test_landmark_text_is_rebuilt_from_the_tokens(self):
        result = real_prediction()
        result["landmarks"][0]["text"] = "<script>"
        self.assertEqual(clean_prediction(result, TEXT)["landmarks"][0]["text"], "Mar Elias church")

    def test_rejects_malformed_results(self):
        def changed(**fields):
            result = real_prediction()
            result.update(fields)
            return result

        tokens = TOKEN_RE.findall(TEXT)
        bad = [
            None,
            [],
            changed(tokens=tokens[1:]),
            changed(tokens="ba3d"),
            changed(tags=["O"]),
            changed(tags=["X"] * len(tokens)),
            changed(landmarks="Mar Elias"),
            changed(landmarks=["Mar Elias"]),
            changed(landmarks=[{"text": "x", "start_token": 3, "end_token": 3}]),
            changed(landmarks=[{"text": "x", "start_token": 0, "end_token": 99}]),
            changed(landmarks=[{"text": "x", "start_token": True, "end_token": 2}]),
            changed(landmarks=[{"text": "x", "start_token": "1", "end_token": 2}]),
        ]
        for result in bad:
            with self.subTest(result=result), self.assertRaises(ValueError):
                clean_prediction(result, TEXT)


class HttpNerJobsTests(FakeApiMixin, SimpleTestCase):
    def client_for(self, **kwargs):
        return HttpNerJobs(self.api_url, **{"timeout": 2, **kwargs})

    def test_rejects_urls_that_are_not_http(self):
        for url in ("", "ftp://nlp/api", "file:///etc/passwd", "localhost:8001"):
            with self.subTest(url=url), self.assertRaises(ImproperlyConfigured):
                HttpNerJobs(url)
        self.assertEqual(HttpNerJobs("http://nlp:8001/api/nlp/").base_url, "http://nlp:8001/api/nlp")

    def test_submit_posts_the_text_and_returns_the_job_id(self):
        self.assertEqual(self.client_for(api_key="s3cret").submit(TEXT), "job-1")
        method, path, headers, body = self.api["requests"][0]
        self.assertEqual((method, path, body), ("POST", "/api/nlp/jobs", {"text": TEXT}))
        self.assertEqual(headers["Authorization"], "Bearer s3cret")
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_no_auth_header_without_a_key(self):
        self.client_for().submit(TEXT)
        self.assertNotIn("Authorization", self.api["requests"][0][2])

    def test_submit_needs_a_job_id(self):
        for body in ({"status": "queued"}, {"job_id": ""}, {"job_id": True}, {"job_id": None}):
            self.api["submit"] = (202, body)
            with self.subTest(body=body), self.assertRaises(NlpUnavailable):
                self.client_for().submit(TEXT)
        self.api["submit"] = (202, {"job_id": 42})
        self.assertEqual(self.client_for().submit(TEXT), "42")

    def test_poll_reports_progress_and_the_cleaned_result(self):
        self.api["poll"] = [
            (200, {"status": "queued"}),
            (200, {"status": "running"}),
            (200, {"status": "done", "result": real_prediction(), "error": None}),
        ]
        jobs, job = self.client_for(), Job("api", "job-1", TEXT, time.time())
        self.assertEqual(jobs.poll(job).status, "queued")
        self.assertEqual(jobs.poll(job).status, "running")
        done = jobs.poll(job)
        self.assertEqual(done.status, "done")
        self.assertEqual(done.prediction, real_prediction())
        self.assertEqual(self.api["requests"][0][1], "/api/nlp/jobs/job-1")

    def test_job_ids_are_escaped_in_the_url(self):
        self.client_for().poll(Job("api", "a/../b c", TEXT, time.time()))
        self.assertEqual(self.api["requests"][0][1], "/api/nlp/jobs/a%2F..%2Fb%20c")

    def test_failed_unknown_and_invalid_jobs(self):
        job = Job("api", "job-1", TEXT, time.time())
        cases = [
            ((200, {"status": "failed", "error": "model crashed"}), "model crashed"),
            ((200, {"status": "failed"}), "failed"),
            ((404, {"detail": "not found"}), "job_not_found"),
            ((200, {"status": "done", "result": {"tokens": []}}), "invalid_response"),
        ]
        for reply, error in cases:
            self.api["poll"] = [reply]
            with self.subTest(reply=reply):
                state = self.client_for().poll(job)
                self.assertEqual((state.status, state.error), ("failed", error))

    def test_unusable_replies_raise_unavailable(self):
        job = Job("api", "job-1", TEXT, time.time())
        for reply in ((500, {"error": "boom"}), (200, b"not json"), (200, ["a", "list"]), (200, {"status": "weird"})):
            self.api["poll"] = [reply]
            with self.subTest(reply=reply), self.assertRaises(NlpUnavailable):
                self.client_for().poll(job)

    def test_oversized_replies_raise_unavailable(self):
        self.api["poll"] = [(200, {"status": "running", "padding": "x" * 200})]
        with mock.patch.object(nlp_jobs, "MAX_RESPONSE_BYTES", 100), self.assertRaises(NlpUnavailable):
            self.client_for().poll(Job("api", "job-1", TEXT, time.time()))

    def test_slow_and_unreachable_apis_raise_unavailable(self):
        self.api["sleep"] = 0.5
        with self.assertRaises(NlpUnavailable):
            self.client_for(timeout=0.1).poll(Job("api", "job-1", TEXT, time.time()))
        with self.assertRaises(NlpUnavailable):
            HttpNerJobs(self.closed_port_url(), timeout=1).submit(TEXT)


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

    @override_settings(WEN_NLP_BACKEND="api", WEN_NLP_API_URL="http://nlp:8001/api/nlp", WEN_NLP_API_TIMEOUT=7,
                       WEN_NLP_API_KEY="k")
    def test_api(self):
        jobs = get_ner_jobs()
        self.assertIsInstance(jobs, HttpNerJobs)
        self.assertEqual((jobs.base_url, jobs.timeout, jobs.api_key), ("http://nlp:8001/api/nlp", 7.0, "k"))
        with self.assertRaises(ImproperlyConfigured):
            get_ner_predictor()  # the real model is only reached through jobs

    @override_settings(WEN_NLP_BACKEND="api", WEN_NLP_API_URL="")
    def test_api_needs_a_url(self):
        with self.assertRaises(ImproperlyConfigured):
            get_ner_jobs()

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
                   WEN_MOCK_NLP_DELAY=0, WEN_NLP_JOB_TIMEOUT=30)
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

    @override_settings(WEN_MOCK_NLP_DELAY=10, WEN_NLP_JOB_TIMEOUT=1)
    def test_a_job_that_runs_too_long_falls_back_to_map_matches(self):
        response = self.status_of(Job("mock", "", TEXT, time.time() - 2))
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        self.assertIsNone(result["nlp"])
        self.assertIsNone(result["primary_landmark"])
        self.assertEqual(result["nlp_error"], "timeout")
        self.assertTrue(result["candidates"])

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
        other_backend = self.status_of(Job("api", "job-1", TEXT, time.time()))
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


@override_settings(WEN_SERVICE_BACKEND="mock", WEN_RESOLVER_BACKEND="mock", WEN_NLP_BACKEND="api",
                   WEN_NLP_API_TIMEOUT=2, WEN_NLP_JOB_TIMEOUT=30)
class ApiJobEndpointTests(FakeApiMixin, JobEndpointMixin, TestCase):
    def setUp(self):
        super().setUp()
        override = override_settings(WEN_NLP_API_URL=self.api_url)
        override.enable()
        self.addCleanup(override.disable)

    def use_url(self, url):
        override = override_settings(WEN_NLP_API_URL=url)
        override.enable()
        self.addCleanup(override.disable)
        get_ner_jobs.cache_clear()

    def test_start_then_poll_the_nlp_api(self):
        response = self.post(self.start_url, {"text": TEXT})
        self.assertEqual(response.status_code, 202)
        job = response.json()["job"]
        self.assertEqual(read_job(job).ref, "job-1")
        self.assertEqual(len(self.api["requests"]), 1)  # starting a job never waits on the model

        self.api["poll"] = [(200, {"status": "running"}), (200, {"status": "done", "result": real_prediction()})]
        self.assertEqual(self.post(self.status_url, {"job": job}).json(), {"status": "running"})
        done = self.post(self.status_url, {"job": job}).json()
        self.assertEqual(done["status"], "done")
        result = done["result"]
        self.assertFalse(result["nlp"]["simulated"])
        self.assertEqual(result["nlp"]["landmarks"], real_prediction()["landmarks"])
        self.assertEqual(result["primary_landmark"]["landmark_id"], "mar-elias-church")

    def test_api_down_at_start_still_gives_map_matches(self):
        self.use_url(self.closed_port_url())
        with self.assertLogs("wen_web.views.public", "WARNING"):
            response = self.post(self.start_url, {"text": TEXT})
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        self.assertEqual((result["nlp"], result["nlp_error"]), (None, "unavailable"))
        self.assertTrue(result["candidates"])

    def test_api_down_while_polling_still_gives_map_matches(self):
        self.api["poll"] = [(503, {"error": "overloaded"})]
        with self.assertLogs("wen_web.views.public", "WARNING"):
            response = self.status_of(Job("api", "job-1", TEXT, time.time()))
        self.assertEqual(response.json()["result"]["nlp_error"], "unavailable")

    def test_failed_job_still_gives_map_matches(self):
        self.api["poll"] = [(200, {"status": "failed", "error": "CUDA out of memory"})]
        with self.assertLogs("wen_web.views.public", "WARNING"):
            response = self.status_of(Job("api", "job-1", TEXT, time.time()))
        self.assertEqual(response.json()["result"]["nlp_error"], "failed")

    def test_the_one_request_endpoint_never_waits_on_the_model(self):
        response = self.post(reverse("web:resolve_api"), {"text": TEXT})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["nlp"], response.json()["nlp_error"]), (None, "not_requested"))
        self.assertEqual(self.api["requests"], [])
