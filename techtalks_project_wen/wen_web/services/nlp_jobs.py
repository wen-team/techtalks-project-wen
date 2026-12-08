"""Landmark NER as background jobs, so a slow model never blocks a page.

The model can take several seconds per description (see wen_nlp/README.md), so the
browser never waits on it in one request. It starts a job, then asks for the result
every few hundred milliseconds while the loading state is on screen:

    POST /ui-api/resolve/jobs/         {"text": "..."}  -> {"status": "queued", "job": "<token>"}
    POST /ui-api/resolve/jobs/status/  {"job": "<token>"} -> {"status": "running"}
                                                          -> {"status": "done", "result": {...}}

The ``job`` token is signed by Django (``django.core.signing``). It carries the text,
the start time and the backend's own job id, so this server keeps no job state of its
own and every gunicorn worker can answer any poll. A browser can only poll jobs this
server started, and only for ``JOB_MAX_AGE`` seconds.

Backends (``settings.WEN_NLP_BACKEND``):

"mock" (default)  ``MockNerJobs``. No model and no network: the result is computed by
                  ``MockLandmarkNERPredictor`` once ``WEN_MOCK_NLP_DELAY`` seconds have
                  passed since the job started.
"api"             ``HttpNerJobs``. Calls the NLP API at ``WEN_NLP_API_URL`` (the NLP lane
                  serves wen_nlp's LandmarkNERPredictor there). The contract it expects is
                  described in wen_web/README.md, "NLP API contract".
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlsplit

from django.core import signing
from django.core.exceptions import ImproperlyConfigured

from .nlp import LABELS, TOKEN_RE, MockLandmarkNERPredictor, NerPrediction

Status = Literal["queued", "running", "done", "failed"]

JOB_SALT = "wen.nlp.job"
JOB_MAX_AGE = 10 * 60  # seconds a job token stays valid
MAX_RESPONSE_BYTES = 256 * 1024


class NlpUnavailable(Exception):
    """The NLP API could not be reached or sent something unusable."""


class NlpJobMissing(NlpUnavailable):
    """The NLP API no longer knows this job (it restarted, or the job expired)."""


@dataclass(frozen=True)
class Job:
    """One NER job, as carried inside the signed token."""

    backend: str
    ref: str  # the backend's own job id ("" for the mock)
    text: str
    started_at: float  # time.time() when the job was submitted

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.started_at)


@dataclass(frozen=True)
class JobState:
    status: Status
    prediction: NerPrediction | None = None
    error: str | None = None


def sign_job(job: Job) -> str:
    data = {"b": job.backend, "r": job.ref, "x": job.text, "t": round(job.started_at, 3)}
    return signing.dumps(data, salt=JOB_SALT, compress=True)


def read_job(token: str) -> Job | None:
    """The job inside a token, or None if the token was changed, is malformed or has expired."""
    if not token or len(token) > 8192:
        return None
    try:
        data = signing.loads(token, salt=JOB_SALT, max_age=JOB_MAX_AGE)
        return Job(backend=str(data["b"]), ref=str(data["r"]), text=str(data["x"]), started_at=float(data["t"]))
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return None


class NerJobBackend(ABC):
    """Starts NER jobs and reports their state. Output matches LandmarkNERPredictor.predict()."""

    simulated: bool = False
    #: True when ``poll`` is instant (no I/O), so the start request can answer at once if the job is done.
    cheap_poll: bool = False

    @abstractmethod
    def submit(self, text: str) -> str:
        """Start a job and return the backend's job id. Raises NlpUnavailable."""

    @abstractmethod
    def poll(self, job: Job) -> JobState:
        """Current state of a job. Raises NlpUnavailable."""


class MockNerJobs(NerJobBackend):
    """Development stand-in: simulates a queue and a slow model without any shared state.

    A job is "queued" for its first moments, "running" until ``delay_seconds`` have passed,
    then "done" with the mock prediction. With no delay it is done straight away.
    """

    simulated = True
    cheap_poll = True

    def __init__(self, delay_seconds: float = 0.0, predictor: MockLandmarkNERPredictor | None = None) -> None:
        self.delay_seconds = max(0.0, float(delay_seconds))
        self.predictor = predictor or MockLandmarkNERPredictor()

    def submit(self, text: str) -> str:
        return ""  # nothing to start: the result is computed when it is due

    def poll(self, job: Job) -> JobState:
        age = job.age
        if age < min(0.6, self.delay_seconds / 3):
            return JobState("queued")
        if age < self.delay_seconds:
            return JobState("running")
        return JobState("done", prediction=self.predictor.predict(job.text))


def clean_prediction(result: object, text: str) -> NerPrediction:
    """Check an API result has LandmarkNERPredictor.predict()'s exact shape. Raises ValueError.

    The tokens must be wen_nlp's tokenisation of the text we sent, because the browser
    turns token indices back into character ranges to highlight the landmarks.
    """
    if not isinstance(result, dict):
        raise ValueError("result is not an object")
    tokens, tags, spans = result.get("tokens"), result.get("tags"), result.get("landmarks")
    if not isinstance(tokens, list) or tokens != TOKEN_RE.findall(text):
        raise ValueError("tokens do not match the text")
    if not isinstance(tags, list) or len(tags) != len(tokens) or any(tag not in LABELS for tag in tags):
        raise ValueError("bad tags")
    if not isinstance(spans, list):
        raise ValueError("bad landmarks")
    landmarks = []
    for span in spans:
        if not isinstance(span, dict):
            raise ValueError("bad landmark")
        start, end = span.get("start_token"), span.get("end_token")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(tokens):
            raise ValueError("bad landmark span")
        landmarks.append({"text": " ".join(tokens[start:end]), "start_token": start, "end_token": end})
    return {"text": text, "tokens": tokens, "tags": tags, "landmarks": landmarks}


class HttpNerJobs(NerJobBackend):
    """Client for the NLP API (contract in wen_web/README.md):

    POST {base}/jobs           {"text": "..."}  -> {"job_id": "...", "status": "queued"}
    GET  {base}/jobs/{job_id}                   -> {"status": "queued" | "running" | "done" | "failed",
                                                    "result": <predict() output> | null, "error": "..." | null}
    """

    def __init__(self, base_url: str, timeout: float = 5.0, api_key: str = "") -> None:
        parts = urlsplit(base_url or "")
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ImproperlyConfigured(f"WEN_NLP_API_URL must be an http(s) URL, got {base_url!r}")
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.api_key = api_key

    def submit(self, text: str) -> str:
        data = self._request("POST", "/jobs", {"text": text})
        job_id = data.get("job_id")
        if not isinstance(job_id, str | int) or isinstance(job_id, bool) or str(job_id) == "":
            raise NlpUnavailable("the NLP API returned no job_id")
        return str(job_id)

    def poll(self, job: Job) -> JobState:
        try:
            data = self._request("GET", f"/jobs/{quote(job.ref, safe='')}")
        except NlpJobMissing:
            return JobState("failed", error="job_not_found")
        status = data.get("status")
        if status in ("queued", "running"):
            return JobState(status)
        if status == "done":
            try:
                return JobState("done", prediction=clean_prediction(data.get("result"), job.text))
            except ValueError:
                return JobState("failed", error="invalid_response")
        if status == "failed":
            return JobState("failed", error=str(data.get("error") or "failed")[:100])
        raise NlpUnavailable(f"unexpected job status {status!r}")

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = {"Accept": "application/json"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(self.base_url + path, data=payload, headers=headers, method=method)
        try:
            # The scheme is limited to http(s) in __init__, so no file:// or custom schemes.
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # nosec B310
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NlpJobMissing(path) from exc
            raise NlpUnavailable(f"HTTP {exc.code} from the NLP API") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise NlpUnavailable(f"NLP API unreachable: {exc}") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise NlpUnavailable("NLP API response too large")
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise NlpUnavailable("NLP API sent invalid JSON") from exc
        if not isinstance(data, dict):
            raise NlpUnavailable("NLP API sent a non-object")
        return data
