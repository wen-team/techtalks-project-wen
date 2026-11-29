"""Public JSON API.

Three kinds of caller:
  * anyone  -> POST /api/landmarks/resolve/           (throttled)
  * a driver holding a share link -> GET  /api/cards/<token>/
                                     POST /api/cards/<token>/delivered/   (Idempotency-Key header)
  * a logged-in owner -> POST /api/addresses/<id>/location-check/        (R3)

Every error has the same shape: {"error": "<code>", "detail": "<message>"}.
"""

import re

from django.urls import reverse
from django.utils import timezone
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from wen_web.services import get_repository, get_resolver

from .resolver import _distance_m

MAX_TEXT = 1000
FAR_FROM_CARD_METERS = 1000  # R3: farther than this from the saved pin -> warn the user
KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def error(code: str, detail: str, http_status: int) -> Response:
    return Response({"error": code, "detail": detail}, status=http_status)


def body(request) -> dict:
    return request.data if isinstance(request.data, dict) else {}


def parse_point(data: dict):
    """(lat, lng) from the body, None when both are absent. Raises ValueError when invalid."""
    lat, lng = data.get("lat"), data.get("lng")
    if lat is None and lng is None:
        return None
    lat, lng = float(lat), float(lng)  # TypeError/ValueError are caught by the callers
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):  # also rejects NaN
        raise ValueError("out of range")
    return lat, lng


def link_unavailable(state: str) -> Response:
    code = 404 if state == "missing" else 410
    return Response(
        {"error": "link_unavailable", "detail": "This link is not available.", "state": state}, status=code
    )


def private(response: Response) -> Response:
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


def card_payload(card, token: str) -> dict:
    """What a driver may see. No owner id, no events."""
    def media_url(asset):
        return reverse("share_media", args=[token, asset.id])

    return {
        "title": card.title,
        "description": card.description,
        "language": card.language,
        "landmark": card.landmark.to_dict() if card.landmark else None,
        "match_quality": card.match_quality,
        "pin": {"lat": card.pin.lat, "lng": card.pin.lng, "source": card.pin.source},
        "building_description": card.building_description,
        "building_color": card.building_color,
        "floor": card.floor,
        "entrance_description": card.entrance_description,
        "directions": card.directions,
        "photos": [{"id": p.id, "url": media_url(p)} for p in card.photos],
        "voice_note": {"id": card.voice_note.id, "url": media_url(card.voice_note)} if card.voice_note else None,
        "expires_at": card.link.expires_at,
    }


class ResolveView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "resolve"

    def post(self, request):
        data = body(request)
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            return error("invalid_text", "text is required.", 400)
        if len(text) > MAX_TEXT:
            return error("text_too_long", f"text must be at most {MAX_TEXT} characters.", 400)
        try:
            near = parse_point(data)
        except (TypeError, ValueError):
            return error("invalid_location", "lat and lng must be valid coordinates.", 400)
        return Response(get_resolver().resolve(text.strip(), near=near).to_dict())


class SharedCardView(APIView):
    authentication_classes = []  # the unguessable token is the only key
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "card"

    def get(self, request, token):
        repo = get_repository()
        card = repo.get_by_token(token)
        state = card.link_state(timezone.now()) if card else "missing"
        if state != "active":
            return private(link_unavailable(state))
        repo.record_link_event(token, "link_opened")
        return private(Response(card_payload(card, token)))


class DeliveredView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "card"

    def post(self, request, token):
        key = request.headers.get("Idempotency-Key", "")
        if not KEY_PATTERN.match(key):
            return error(
                "invalid_idempotency_key",
                "Send an Idempotency-Key header of 8-64 letters, digits, '-' or '_'.",
                400,
            )
        repo = get_repository()
        card = repo.mark_delivered(token, idempotency_key=key)
        if card is None:
            ended = repo.get_by_token(token)
            state = ended.link_state(timezone.now()) if ended else "missing"
            return private(link_unavailable(state))
        return private(Response({"status": "delivered", "delivered_at": card.link.delivered_at}))


class LocationCheckView(APIView):
    """R3: is the user's current position far from the pin of the card they are about to share?"""

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "card"

    def post(self, request, address_id):
        card = get_repository().get_for_owner(request.user.id, address_id)
        if card is None:
            return error("not_found", "Address not found.", 404)
        try:
            point = parse_point(body(request))
        except (TypeError, ValueError):
            return error("invalid_location", "lat and lng must be valid coordinates.", 400)
        if point is None:
            return error("invalid_location", "lat and lng are required.", 400)
        distance = _distance_m(point[0], point[1], card.pin.lat, card.pin.lng)
        return Response({
            "distance_m": round(distance),
            "threshold_m": FAR_FROM_CARD_METERS,
            "far_from_card": distance > FAR_FROM_CARD_METERS,
        })