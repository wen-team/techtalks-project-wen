"""Landmark NER as background jobs, so a slow model never blocks a page.

The model can take seconds per description (see wen_nlp/README.md), so the browser
never waits on it in the request that starts the work. It starts a job, then asks
for the result every few hundred milliseconds while the loading state is on screen:

    POST /ui-api/resolve/jobs/         {"text": "..."}  -> {"status": "queued", "job": "<token>"}
    POST /ui-api/resolve/jobs/status/  {"job": "<token>"} -> {"status": "running"}
                                                          -> {"status": "done", "result": {...}}

The ``job`` token is signed by Django (``django.core.signing``). It carries the text,
the start time and the backend's own job id, so this server keeps no job state of its
own and every gunicorn worker can answer any poll. A browser can only poll jobs this
server started, and only for ``JOB_MAX_AGE`` seconds.

Backends (``settings.WEN_NLP_BACKEND``):

"mock" (default)  ``MockNerJobs``. No model and no network: "queued", then "running"
                  until ``WEN_MOCK_NLP_DELAY`` seconds have passed, then the mock result.
"http"            ``PredictorJobs`` around the NLP service client
                  (``HttpLandmarkNERPredictor``, wen_nlp/service.py). The service answers
                  in one call, capped by ``WEN_NLP_TIMEOUT``, so the job is done on the
                  first poll; the request that starts it returns at once.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

from django.core import signing

from .nlp import LandmarkNER, MockLandmarkNERPredictor, NerPrediction

Status = Literal["queued", "running", "done"]

JOB_SALT = "wen.nlp.job"
JOB_MAX_AGE = 10 * 60  # seconds a job token stays valid


@dataclass(frozen=True)
class Job:
    """One NER job, as carried inside the signed token."""

    backend: str
    ref: str  # the backend's own job id ("" when it has none)
    text: str
    started_at: float  # time.time() when the job was submitted

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.started_at)


@dataclass(frozen=True)
class JobState:
    status: Status
    prediction: NerPrediction | None = None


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
    #: The status the browser sees right after starting a job.
    first_status: Status = "queued"
    #: True when ``poll`` is instant (no I/O), so the start request can answer at once if the job is done.
    cheap_poll: bool = False

    @abstractmethod
    def submit(self, text: str) -> str:
        """Start a job and return the backend's job id."""

    @abstractmethod
    def poll(self, job: Job) -> JobState:
        """Current state of a job."""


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


class PredictorJobs(NerJobBackend):
    """Runs a one-call predictor (the NLP service client) on the browser's first poll.

    Starting the job returns at once with "running"; the next poll makes the call, which
    the client caps at ``WEN_NLP_TIMEOUT`` seconds and which never raises (it answers "no
    landmarks" when the service is down, see ``HttpLandmarkNERPredictor``).
    """

    first_status = "running"

    def __init__(self, predictor: LandmarkNER) -> None:
        self.predictor = predictor
        self.simulated = predictor.simulated

    def submit(self, text: str) -> str:
        return ""

    def poll(self, job: Job) -> JobState:
        return JobState("done", prediction=self.predictor.predict(job.text))
