"""
PW-24: import every landmark and place in Lebanon from the Geofabrik OSM file.

    1. Download https://download.geofabrik.de/asia/lebanon-latest.osm.pbf
    2. Put it in wen_api/data/  (it is gitignored, too big for git)
    3. python manage.py import_osm

It replaces the OSM landmarks (including the 2047 from the CSV) and all places,
then gives every landmark the name of its nearest place as its area.
Safe to run again whenever you download a newer file.
"""
import time
from pathlib import Path

from django.contrib.gis.geos import Point
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from wen_api.models import Landmark, LandmarkAlias, Place
from wen_api.osm import read_osm
from wen_api.text import normalize_phrase

DEFAULT_FILE = Path(__file__).resolve().parents[2] / "data" / "lebanon-latest.osm.pbf"
ALIAS_FIELDS = ["name", "name_ar", "name_en", "alt_name", "brand"]
MAX_AREA_DISTANCE_M = 5000  # further than this from every place: leave the area empty
BATCH = 2000

# For each landmark: look at the 8 closest places on the flat map (fast, uses the spatial
# index), then pick the closest of them in real metres (geography), within the limit.
NEAREST_PLACE_SQL = """
UPDATE {landmark} AS l
SET area = near.area, area_ar = near.area_ar
FROM {landmark} AS l2
CROSS JOIN LATERAL (
    SELECT c.area, c.area_ar
    FROM (
        SELECT COALESCE(NULLIF(p.name_en, ''), p.name) AS area, p.name_ar AS area_ar, p.location
        FROM {place} AS p
        ORDER BY p.location <-> l2.location
        LIMIT 8
    ) AS c
    WHERE ST_DWithin(c.location::geography, l2.location::geography, %s)
    ORDER BY ST_Distance(c.location::geography, l2.location::geography)
    LIMIT 1
) AS near
WHERE l.id = l2.id AND l.source = 'osm'
"""


def alias_rows(landmark, row):
    """Every way of writing the landmark, normalised the same way the resolver searches."""
    seen = set()
    for column in ALIAS_FIELDS:
        for value in row.get(column, "").split(";"):  # OSM lists several names as "a;b"
            value = value.strip()
            key = normalize_phrase(value)
            if key and key not in seen:
                seen.add(key)
                yield LandmarkAlias(landmark=landmark, alias=value[:255], normalized=key[:255])


class Command(BaseCommand):
    help = "Import all landmarks and places from a Geofabrik .osm.pbf file"

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?", default=str(DEFAULT_FILE),
                            help="path to lebanon-latest.osm.pbf")

    def handle(self, *args, **options):
        path = Path(options["file"])
        if not path.exists():
            raise CommandError(
                f"{path} not found. Download lebanon-latest.osm.pbf from "
                "https://download.geofabrik.de/asia/lebanon.html and put it in wen_api/data/"
            )

        started = time.monotonic()
        self.stdout.write(f"Reading {path.name} ...")
        data = read_osm(path)
        self.stdout.write(f"  found {len(data.landmarks)} landmarks and {len(data.places)} places "
                          f"({data.broken_areas} broken outlines skipped)")

        with transaction.atomic():  # all or nothing
            _, per_model = Landmark.objects.filter(source="osm").delete()
            removed = per_model.get("wen_api.Landmark", 0)
            Place.objects.all().delete()

            Place.objects.bulk_create(
                (Place(osm_id=p["osm_id"], name=p["name"][:255], name_ar=p["name_ar"][:255],
                       name_en=p["name_en"][:255], kind=p["kind"],
                       location=Point(p["lon"], p["lat"], srid=4326)) for p in data.places),
                batch_size=BATCH,
            )

            landmarks = [
                Landmark(osm_id=row["osm_id"], name=row["name"][:255], name_ar=row["name_ar"][:255],
                         name_en=row["name_en"][:255], brand=row["brand"][:255],
                         category=row["category"][:100], source="osm",
                         location=Point(row["lon"], row["lat"], srid=4326))
                for row in data.landmarks
            ]
            Landmark.objects.bulk_create(landmarks, batch_size=BATCH)  # fills each landmark's id

            aliases = [a for lm, row in zip(landmarks, data.landmarks, strict=True) for a in alias_rows(lm, row)]
            LandmarkAlias.objects.bulk_create(aliases, batch_size=BATCH)

            self.stdout.write("  giving every landmark the area of its nearest place ...")
            with connection.cursor() as cursor:
                cursor.execute(
                    NEAREST_PLACE_SQL.format(landmark=Landmark._meta.db_table, place=Place._meta.db_table),
                    [MAX_AREA_DISTANCE_M],
                )

        with_area = Landmark.objects.filter(source="osm").exclude(area="").count()
        self.stdout.write(self.style.SUCCESS(
            f"Imported {len(landmarks)} landmarks, {len(aliases)} aliases and {len(data.places)} places "
            f"(removed {removed} old landmarks). {with_area} landmarks have an area. "
            f"Took {time.monotonic() - started:.0f}s."
        ))
