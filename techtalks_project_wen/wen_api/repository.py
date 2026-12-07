"""Real address store: PostgreSQL through the Django ORM.

Implements the same interface as the development JSON store
(wen_web/services/base.py), so the frontend keeps working unchanged.
"""

from __future__ import annotations

import mimetypes
import os
import secrets
from collections.abc import Iterable
from datetime import timedelta
from typing import BinaryIO

from django.contrib.gis.geos import Point
from django.db import transaction
from django.utils import timezone
from wen_web.services import types as t
from wen_web.services.base import AddressRepository

from . import models as orm

EDITABLE_FIELDS = (
    "title", "description", "language", "building_description", "building_color",
    "floor", "entrance_description", "directions",
)


# ----------------------------------------------------------------- converters
def _asset(m: orm.MediaAsset) -> t.MediaAsset:
    return t.MediaAsset(m.id, m.kind, os.path.basename(m.file.name), m.content_type, m.size)


def _link(m: orm.ShareLink) -> t.ShareLink:
    return t.ShareLink(m.token, m.created_at, m.expires_at, m.revoked_at, m.delivered_at)


def _card(m: orm.AddressCard) -> t.AddressCard:
    try:
        link = _link(m.link)
    except orm.ShareLink.DoesNotExist:
        link = None
    media = list(m.media.all())
    voice = next((a for a in media if a.kind == "voice"), None)
    return t.AddressCard(
        id=m.id,
        owner_id=m.owner_id,
        title=m.title,
        description=m.description,
        language=m.language,
        landmark=t.Landmark.from_dict(m.landmark),
        pin=t.Pin(lat=m.location.y, lng=m.location.x, source=m.pin_source),
        match_quality=m.match_quality or None,
        building_description=m.building_description,
        building_color=m.building_color,
        floor=m.floor,
        entrance_description=m.entrance_description,
        directions=m.directions,
        photos=[_asset(a) for a in media if a.kind == "photo"],
        voice_note=_asset(voice) if voice else None,
        created_at=m.created_at,
        updated_at=m.updated_at,
        last_used_at=m.last_used_at,
        link=link,
        events=[t.Event(e.type, e.at) for e in m.events.all()],
    )


def _point(pin: t.Pin) -> Point:
    return Point(pin.lng, pin.lat, srid=4326)  # x = longitude, y = latitude


def _cards():
    return orm.AddressCard.objects.select_related("link").prefetch_related("media", "events")


class DbAddressRepository(AddressRepository):
    # ---------------------------------------------------------------- helpers
    def _get(self, address_id: str) -> t.AddressCard | None:
        m = _cards().filter(pk=address_id).first()
        return _card(m) if m else None

    def _store_file(self, card: orm.AddressCard, upload, kind: str) -> None:
        content_type = upload.content_type or "application/octet-stream"
        ext = mimetypes.guess_extension(content_type) or os.path.splitext(upload.name)[1] or ""
        if ext == ".weba":
            ext = ".webm"
        asset = orm.MediaAsset(card=card, kind=kind, content_type=content_type, size=upload.size)
        asset.file.save(f"{asset.id}{ext}", upload, save=False)
        asset.save()

    def _delete_asset(self, asset: orm.MediaAsset) -> None:
        asset.file.delete(save=False)
        asset.delete()

    def _event(self, card_id: str, type_: str) -> None:
        orm.Event.objects.create(card_id=card_id, type=type_)

    # ------------------------------------------------------------- owner side
    def list_for_owner(self, owner_id: int) -> list[t.AddressCard]:
        qs = _cards().filter(owner_id=owner_id).order_by("-last_used_at", "-created_at")
        return [_card(m) for m in qs]

    def get_for_owner(self, owner_id: int, address_id: str) -> t.AddressCard | None:
        m = _cards().filter(pk=address_id, owner_id=owner_id).first()
        return _card(m) if m else None

    @transaction.atomic
    def create(self, owner_id: int, data: dict, photos: Iterable, voice_note=None) -> t.AddressCard:
        landmark = data.get("landmark")
        m = orm.AddressCard.objects.create(
            owner_id=owner_id,
            title=data["title"],
            description=data["description"],
            language=data.get("language") or "en",
            landmark=landmark.to_dict() if landmark else None,
            location=_point(data["pin"]),
            pin_source=data["pin"].source,
            match_quality=data.get("match_quality") or "",
            building_description=data.get("building_description", ""),
            building_color=data.get("building_color", ""),
            floor=data.get("floor", ""),
            entrance_description=data.get("entrance_description", ""),
            directions=data.get("directions", ""),
        )
        for f in photos:
            self._store_file(m, f, "photo")
        if voice_note:
            self._store_file(m, voice_note, "voice")
        self._event(m.id, "created")
        return self._get(m.id)

    @transaction.atomic
    def update(self, owner_id, address_id, data, new_photos=(), remove_photo_ids=(), voice_note=None,
               remove_voice_note=False):
        m = orm.AddressCard.objects.select_for_update().filter(pk=address_id, owner_id=owner_id).first()
        if m is None:
            return None
        for name in EDITABLE_FIELDS:
            if name in data:
                setattr(m, name, data[name])
        if "match_quality" in data:
            m.match_quality = data["match_quality"] or ""
        if "pin" in data:
            m.location = _point(data["pin"])
            m.pin_source = data["pin"].source
        if "landmark" in data:
            m.landmark = data["landmark"].to_dict() if data["landmark"] else None
        m.save()

        for asset in m.media.filter(kind="photo", id__in=list(remove_photo_ids)):
            self._delete_asset(asset)
        for f in new_photos:
            self._store_file(m, f, "photo")
        if remove_voice_note or voice_note:
            for asset in m.media.filter(kind="voice"):
                self._delete_asset(asset)
        if voice_note:
            self._store_file(m, voice_note, "voice")
        return self._get(m.id)

    @transaction.atomic
    def delete(self, owner_id: int, address_id: str) -> bool:
        m = orm.AddressCard.objects.filter(pk=address_id, owner_id=owner_id).first()
        if m is None:
            return False
        for asset in m.media.all():
            asset.file.delete(save=False)
        m.delete()  # link, events and media rows go with it
        return True

    def touch(self, owner_id: int, address_id: str) -> None:
        orm.AddressCard.objects.filter(pk=address_id, owner_id=owner_id).update(last_used_at=timezone.now())

    @transaction.atomic
    def issue_link(self, owner_id: int, address_id: str, ttl_hours: int) -> t.AddressCard | None:
        m = orm.AddressCard.objects.select_for_update().filter(pk=address_id, owner_id=owner_id).first()
        if m is None:
            return None
        now = timezone.now()
        # One row per card: replacing the row is what kills the old link (PRD R1).
        orm.ShareLink.objects.update_or_create(card=m, defaults={
            "token": secrets.token_urlsafe(18),
            "created_at": now,
            "expires_at": now + timedelta(hours=ttl_hours),
            "revoked_at": None,
            "delivered_at": None,
        })
        m.last_used_at = now
        m.save(update_fields=["last_used_at", "updated_at"])
        self._event(m.id, "link_created")
        return self._get(m.id)

    @transaction.atomic
    def revoke_link(self, owner_id: int, address_id: str) -> t.AddressCard | None:
        link = orm.ShareLink.objects.select_for_update().filter(card_id=address_id, card__owner_id=owner_id).first()
        now = timezone.now()
        if link is None or _link(link).state(now) != "active":
            return None
        link.revoked_at = now
        link.save(update_fields=["revoked_at"])
        self._event(address_id, "link_revoked")
        return self._get(address_id)

    def stats_for_owner(self, owner_id: int) -> t.OwnerStats:
        now = timezone.now()
        events = orm.Event.objects.filter(card__owner_id=owner_id)
        active = orm.ShareLink.objects.filter(
            card__owner_id=owner_id, revoked_at__isnull=True, delivered_at__isnull=True, expires_at__gt=now
        )
        return t.OwnerStats(
            addresses=orm.AddressCard.objects.filter(owner_id=owner_id).count(),
            active_links=active.count(),
            link_opens=events.filter(type="link_opened").count(),
            deliveries=events.filter(type="delivered").count(),
            landmark_confirmations=events.filter(type="landmark_confirmed").count(),
            landmark_rejections=events.filter(type="landmark_rejected").count(),
        )

    # ------------------------------------------------------------- link side
    def get_by_token(self, token: str) -> t.AddressCard | None:
        if not token:
            return None
        link = orm.ShareLink.objects.filter(token=token).first()
        return self._get(link.card_id) if link else None

    @transaction.atomic
    def record_link_event(self, token: str, event_type: str) -> t.AddressCard | None:
        link = orm.ShareLink.objects.select_for_update().filter(token=token).first()
        if link is None or _link(link).state(timezone.now()) != "active":
            return None
        self._event(link.card_id, event_type)
        if event_type == "link_opened":
            orm.AddressCard.objects.filter(pk=link.card_id).update(last_used_at=timezone.now())
        return self._get(link.card_id)

    @transaction.atomic
    def mark_delivered(self, token: str, idempotency_key: str = "") -> t.AddressCard | None:
        # select_for_update makes two simultaneous confirms queue up.
        link = orm.ShareLink.objects.select_for_update().filter(token=token).first()
        if link is None:
            return None
        now = timezone.now()
        if link.delivered_at and idempotency_key and link.delivery_key == idempotency_key:
            return self._get(link.card_id)  # the same request again (bad 4G retry): same answer
        if _link(link).state(now) != "active":
            return None
        link.delivered_at = now
        link.delivery_key = idempotency_key
        link.save(update_fields=["delivered_at", "delivery_key"])
        self._event(link.card_id, "delivered")
        return self._get(link.card_id)

    # ----------------------------------------------------------------- media
    def open_media(self, address: t.AddressCard, asset_id: str) -> tuple[BinaryIO, str] | None:
        asset = orm.MediaAsset.objects.filter(card_id=address.id, pk=asset_id).first()
        if asset is None or not asset.file:
            return None
        try:
            return asset.file.open("rb"), asset.content_type
        except FileNotFoundError:
            return None