import json
import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from ..services import get_ner_jobs, get_ner_predictor, get_resolver, nlp_backend_name
from ..services.nlp import NerPrediction, primary_landmark
from ..services.nlp_jobs import Job, NlpUnavailable, read_job, sign_job
from ..services.types import AddressCard, Pin
from .common import map_payload

logger = logging.getLogger(__name__)

MAX_DESCRIPTION = 1000
POLL_AFTER_MS = 400  # when the browser should ask about a new job for the first time


def _example_card() -> AddressCard:
    """A clearly labelled sample card for the landing page. Not stored anywhere."""
    landmark = get_resolver().get_landmark("mar-elias-church")
    return AddressCard(
        id="example",
        owner_id=0,
        title=_("Rima's flat, Mar Elias"),
        description="After Mar Elias church, second right, next to Abu Ali's bakery, "
                    "the building with green shutters, third floor.",
        language="en",
        landmark=landmark,
        pin=Pin(lat=landmark.lat, lng=landmark.lng, source="landmark") if landmark else Pin(33.8873, 35.4867, "manual"),
        match_quality="strong",
        building_color="green",
        building_description=_("Five floors, green shutters, a pharmacy on the ground floor."),
        floor="3",
        entrance_description=_("Glass door to the left of the pharmacy. Press 3B."),
        directions=_("Take the second street on the right after the church. The building is next to Abu Ali's bakery."),
    )


@require_GET
def landing(request):
    card = _example_card()
    return render(request, "wen/pages/landing.html", {"example": card, "example_map": map_payload(card)})


def _read_json(request) -> dict | None:
    try:
        payload = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _read_text(request) -> tuple[str, JsonResponse | None]:
    """The description from a {"text": "..."} body, or an error response."""
    payload = _read_json(request)
    if payload is None:
        return "", JsonResponse({"error": "invalid_json"}, status=400)
    text = str(payload.get("text", "")).strip()
    if len(text) < 6:
        return "", JsonResponse({"error": "too_short"}, status=422)
    if len(text) > MAX_DESCRIPTION:
        return "", JsonResponse({"error": "too_long"}, status=422)
    return text, None


@require_POST
def resolve_api(request):
    """POST {"text": "..."} -> candidate landmarks, in one request.

    Kept for API clients and tests. The browser uses the job endpoints below instead,
    because the real NER model can take seconds. With WEN_NLP_BACKEND="api" this
    endpoint never waits on the model: it answers with map matches only (``nlp`` null).
    CSRF-protected; the frontend sends the token from the page.
    """
    text, error = _read_text(request)
    if error:
        return error
    return JsonResponse(resolve_payload(text))


@dataclass(frozen=True)
class NlpOutcome:
    """What the NER step produced for one description."""

    prediction: NerPrediction | None = None
    simulated: bool = False
    error: str | None = None  # why there is no prediction: "unavailable", "timeout", "failed"...


def instant_nlp(text: str) -> NlpOutcome:
    """NER within the current request: only the mock can do that. The real model runs as a job."""
    if nlp_backend_name() != "mock":
        return NlpOutcome(error="not_requested")
    predictor = get_ner_predictor()
    return NlpOutcome(predictor.predict(text), simulated=predictor.simulated)


def resolve_payload(text: str, nlp: NlpOutcome | None = None) -> dict:
    """Resolver candidates + the NER prediction + the primary landmark, as one JSON body.

    ``nlp`` is the NER output unchanged (same keys as wen_nlp's LandmarkNERPredictor),
    or null when NER was unavailable; ``nlp_error`` then says why, and the user still
    gets the resolver's map matches. ``primary_landmark`` is the landmark to navigate
    to; its candidate is moved first.
    """
    if nlp is None:
        nlp = instant_nlp(text)
    resolution = get_resolver().resolve(text)
    payload = resolution.to_dict()
    primary = primary_landmark(nlp.prediction, resolution) if nlp.prediction else None
    if primary and primary["landmark_id"]:
        payload["candidates"].sort(key=lambda c: c["landmark"]["id"] != primary["landmark_id"])
    payload["nlp"] = {**nlp.prediction, "simulated": nlp.simulated} if nlp.prediction else None
    payload["nlp_error"] = nlp.error
    payload["primary_landmark"] = primary
    payload["simulated"] = payload["simulated"] or nlp.simulated
    return payload


def _job_reply(job: Job) -> JsonResponse:
    """Poll the job once. Finished (or given up) -> the full result; otherwise its status."""
    jobs = get_ner_jobs()
    try:
        state = jobs.poll(job)
    except NlpUnavailable as exc:
        logger.warning("NLP API unavailable while polling a job: %s", exc)
        return _done(job.text, NlpOutcome(error="unavailable"))
    if state.status == "done":
        return _done(job.text, NlpOutcome(state.prediction, simulated=jobs.simulated))
    if state.status == "failed":
        logger.warning("NER job failed: %s", state.error)
        return _done(job.text, NlpOutcome(error="failed"))
    if job.age > getattr(settings, "WEN_NLP_JOB_TIMEOUT", 30):
        logger.warning("NER job still %s after %.0f s; answering without it", state.status, job.age)
        return _done(job.text, NlpOutcome(error="timeout"))
    return JsonResponse({"status": state.status}, status=202)


def _done(text: str, nlp: NlpOutcome) -> JsonResponse:
    return JsonResponse({"status": "done", "result": resolve_payload(text, nlp)})


@require_POST
def resolve_job_start(request):
    """POST {"text": "..."} -> start reading a description in the background.

    Answers 202 {"status": "queued", "job": "<token>", "poll_after_ms": 400}, or straight
    away with 200 {"status": "done", "result": {...}} when the result is already known
    (the mock with no delay, or the NLP API down: then the map matches come back alone).
    """
    text, error = _read_text(request)
    if error:
        return error
    jobs = get_ner_jobs()
    try:
        ref = jobs.submit(text)
    except NlpUnavailable as exc:
        logger.warning("NLP API unavailable, resolving without NER: %s", exc)
        return _done(text, NlpOutcome(error="unavailable"))
    job = Job(backend=nlp_backend_name(), ref=ref, text=text, started_at=time.time())
    if jobs.cheap_poll:
        reply = _job_reply(job)
        if reply.status_code == 200:
            return reply
    return JsonResponse({"status": "queued", "job": sign_job(job), "poll_after_ms": POLL_AFTER_MS}, status=202)


@require_POST
def resolve_job_status(request):
    """POST {"job": "<token>"} -> 202 {"status": "queued" | "running"} or 200 {"status": "done", "result": {...}}.

    POST rather than GET so the description inside the token never lands in URLs or access logs.
    """
    payload = _read_json(request)
    if payload is None:
        return JsonResponse({"error": "invalid_json"}, status=400)
    job = read_job(str(payload.get("job", "")))
    if job is None or job.backend != nlp_backend_name():
        return JsonResponse({"error": "job_not_found"}, status=404)
    return _job_reply(job)
