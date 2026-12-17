import json
import time
from dataclasses import dataclass, replace

from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from ..services import get_ner_jobs, get_ner_predictor, get_resolver, nlp_backend_name
from ..services.nlp import (
    NerPrediction,
    candidate_ranges,
    primary_landmark,
    span_char_ranges,
)
from ..services.nlp_jobs import Job, read_job, sign_job
from ..services.types import AddressCard, Pin
from .common import map_payload

MAX_CANDIDATES = 3  # same as the resolvers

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

    Kept for API clients and tests; the browser uses the job endpoints below, so the
    page never waits on the model in one request. CSRF-protected; the frontend sends
    the token from the page.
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
    error: str | None = None  # "unavailable" when the NLP service gave nothing usable


def nlp_outcome(prediction: NerPrediction, simulated: bool) -> NlpOutcome:
    # The service client answers "no tokens at all" when the service is down or sent
    # nonsense (HttpLandmarkNERPredictor). Real output always has tokens: text is >= 6 chars.
    error = None if prediction["tokens"] else "unavailable"
    return NlpOutcome(prediction, simulated=simulated, error=error)


def resolve_payload(text: str, nlp: NlpOutcome | None = None) -> dict:
    """Resolver candidates + the NER prediction + the primary landmark, as one JSON body.

    ``nlp`` is the NER output unchanged (same keys as wen_nlp's LandmarkNERPredictor).
    ``nlp_error`` is null, or "unavailable" when the NLP service could not help; the
    user still gets the resolver's map matches. ``primary_landmark`` is the landmark to
    navigate to; its candidate is moved first. Each NER landmark is looked up on its own
    (``resolve_mention``: name, category, area and distance) before the full-text matches,
    and when the NER found landmarks, full-text matches outside them are dropped.
    Without ``nlp``, NER runs here and now.
    """
    if nlp is None:
        predictor = get_ner_predictor()
        nlp = nlp_outcome(predictor.predict(text), predictor.simulated)
    resolver = get_resolver()
    resolution = resolver.resolve(text)
    found: list = []  # resolve_mention's candidates for the NER span that became the primary landmark

    def find(mention: str):
        candidates = resolver.resolve_mention(mention, text)
        if candidates:
            found.extend(candidates)
            return candidates[0]
        return None

    primary = primary_landmark(nlp.prediction, resolution, find) if nlp.prediction else None
    if nlp.prediction and nlp.prediction.get("landmarks"):
        # The NER saw landmarks: drop full-text matches outside them (a word like "cafe" in
        # "ana bel cafe" is not where the driver goes), and add the per-landmark lookups first.
        spans = span_char_ranges(nlp.prediction)
        kept = {
            landmark_id
            for c_start, c_end, landmark_id in candidate_ranges(resolution)
            if any(c_start < end and start < c_end for start, end in spans)
        }
        merged, seen = [], set()
        for candidate in [*found, *(c for c in resolution.candidates if c.landmark.id in kept)]:
            if candidate.landmark.id not in seen:
                seen.add(candidate.landmark.id)
                merged.append(candidate)
        resolution = replace(resolution, candidates=merged[:MAX_CANDIDATES])
    payload = resolution.to_dict()
    if primary and primary["landmark_id"]:
        payload["candidates"].sort(key=lambda c: c["landmark"]["id"] != primary["landmark_id"])
    payload["nlp"] = {**nlp.prediction, "simulated": nlp.simulated} if nlp.prediction else None
    payload["nlp_error"] = nlp.error
    payload["primary_landmark"] = primary
    payload["simulated"] = payload["simulated"] or nlp.simulated
    return payload


def _job_reply(job: Job) -> JsonResponse:
    """Poll the job once: the full result when it is done, otherwise its status."""
    jobs = get_ner_jobs()
    state = jobs.poll(job)
    if state.status != "done":
        return JsonResponse({"status": state.status}, status=202)
    result = resolve_payload(job.text, nlp_outcome(state.prediction, jobs.simulated))
    return JsonResponse({"status": "done", "result": result})


@require_POST
def resolve_job_start(request):
    """POST {"text": "..."} -> start reading a description in the background.

    Answers 202 {"status": "queued" | "running", "job": "<token>", "poll_after_ms": 400},
    or 200 {"status": "done", "result": {...}} when the result is already known (the mock
    with no delay).
    """
    text, error = _read_text(request)
    if error:
        return error
    jobs = get_ner_jobs()
    job = Job(backend=nlp_backend_name(), ref=jobs.submit(text), text=text, started_at=time.time())
    if jobs.cheap_poll:
        reply = _job_reply(job)
        if reply.status_code == 200:
            return reply
    return JsonResponse(
        {"status": jobs.first_status, "job": sign_job(job), "poll_after_ms": POLL_AFTER_MS}, status=202
    )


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
