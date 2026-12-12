#from django.db import models
import secrets

from django.conf import settings

# Create your models here.
# GeoDjango models: same as django.db.models, plus map fields like PointField
from django.contrib.gis.db import models
from django.utils import timezone

from .storage import PrivateStorage


class Landmark(models.Model):
    """A known place (shop, church, school...) that people use in directions."""

    name = models.CharField(max_length=255)                  # main name from OSM
    name_ar = models.CharField(max_length=255, blank=True)   # Arabic name, if any
    name_en = models.CharField(max_length=255, blank=True)   # English name, if any
    brand = models.CharField(max_length=255, blank=True)     # e.g. "Spinneys", "Total"
    category = models.CharField(max_length=100, blank=True)  # e.g. "amenity=pharmacy"
    area = models.CharField(max_length=100, blank=True)      # e.g. "Hamra"
    area_ar = models.CharField(max_length=100, blank=True)   # e.g. "الحمرا" (from the nearest Place)
    location = models.PointField(srid=4326)                  # lon/lat on the map (GPS)
    source = models.CharField(max_length=20, default="osm")  # where the row came from
    osm_id = models.CharField(max_length=30, blank=True)     # e.g. "n123" (node) or "a456" (area)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["area"])]

    def __str__(self):
        return f"{self.name} ({self.area})"


class Place(models.Model):
    """A city, town, village or neighbourhood from OSM (place=*). Gives each landmark its area."""

    name = models.CharField(max_length=255)                  # main name from OSM
    name_ar = models.CharField(max_length=255, blank=True)
    name_en = models.CharField(max_length=255, blank=True)
    kind = models.CharField(max_length=20)                   # city, town, village, suburb, neighbourhood...
    location = models.PointField(srid=4326)
    osm_id = models.CharField(max_length=30, blank=True)

    def __str__(self):
        return f"{self.name_en or self.name} ({self.kind})"

    @property
    def display_name(self):
        """The name we show and store as a landmark's area: English if OSM has it."""
        return self.name_en or self.name


class LandmarkAlias(models.Model):
    """Every other way people write the same landmark (Arabic, English, brand, Arabizi...)."""

    landmark = models.ForeignKey(Landmark, on_delete=models.CASCADE, related_name="aliases")
    alias = models.CharField(max_length=255)                   # as written
    normalized = models.CharField(max_length=255, db_index=True)  # lowercase, for searching

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["landmark", "normalized"], name="unique_alias_per_landmark")
        ]

    def __str__(self):
        return self.alias
    


def media_path(instance, filename):
    return f"{instance.card_id}/{filename}"

def new_id():
        return secrets.token_hex(8)  # same id shape the frontend already uses


class AddressCard(models.Model):
    """One saved address of one user (R1)."""

    id = models.CharField(primary_key=True, max_length=16, default=new_id, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="address_cards")
    title = models.CharField(max_length=120)
    description = models.TextField()
    language = models.CharField(max_length=10, default="en")
    # A copy of the landmark at save time, not a foreign key, because
    # import_landmarks deletes and re-creates landmark rows.
    landmark = models.JSONField(null=True, blank=True)
    location = models.PointField(srid=4326)                           # x = lng, y = lat
    pin_source = models.CharField(max_length=10, default="manual")
    match_quality = models.CharField(max_length=10, blank=True)
    building_description = models.TextField(blank=True)
    building_color = models.CharField(max_length=30, blank=True)
    floor = models.CharField(max_length=10, blank=True)
    entrance_description = models.TextField(blank=True)
    directions = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    last_used_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["owner", "-last_used_at"])]

    def __str__(self):
        return f"{self.title} ({self.owner_id})"


class MediaAsset(models.Model):
    """An entrance photo or the voice note of a card."""

    KINDS = [("photo", "photo"), ("voice", "voice")]

    id = models.CharField(primary_key=True, max_length=16, default=new_id, editable=False)
    card = models.ForeignKey(AddressCard, on_delete=models.CASCADE, related_name="media")
    kind = models.CharField(max_length=5, choices=KINDS)
    file = models.FileField(upload_to=media_path, storage=PrivateStorage())
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    caption = models.CharField(max_length=200, blank=True)            # the PRD wants captioned photos
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]


class ShareLink(models.Model):
    """The private link of a card. One row per card, so a new link replaces the old one (R1)."""

    card = models.OneToOneField(AddressCard, on_delete=models.CASCADE, related_name="link")
    token = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    delivery_key = models.CharField(max_length=64, blank=True)  # Idempotency-Key of the confirm

class Event(models.Model):
    """Things that happened to a card (created, link_opened, delivered...)."""

    card = models.ForeignKey(AddressCard, on_delete=models.CASCADE, related_name="events")
    type = models.CharField(max_length=30)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["card", "type"])]