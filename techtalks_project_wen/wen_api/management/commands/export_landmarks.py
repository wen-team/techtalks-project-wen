"""
Write the landmarks in the database to a CSV, for the NLP training data generator.

    python manage.py import_osm          # first, to have all of Lebanon in the DB
    python manage.py export_landmarks    # writes wen_nlp/landmarks.csv

Same columns as the PW-5 file (area, name, name_ar, name_en, alt_name, brand, category, lat, lon).
alt_name holds the other aliases, separated by ";".
"""
import csv
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db.models import Prefetch

from wen_api.models import Landmark, LandmarkAlias

DEFAULT_FILE = Path(__file__).resolve().parents[3] / "wen_nlp" / "landmarks.csv"
COLUMNS = ["area", "name", "name_ar", "name_en", "alt_name", "brand", "category", "lat", "lon"]


class Command(BaseCommand):
    help = "Export landmarks to a CSV (default: wen_nlp/landmarks.csv)"

    def add_arguments(self, parser):
        parser.add_argument("--output", default=str(DEFAULT_FILE))

    def handle(self, *args, **options):
        landmarks = Landmark.objects.order_by("id").prefetch_related(
            Prefetch("aliases", queryset=LandmarkAlias.objects.order_by("id"))
        )
        count = 0
        with open(options["output"], "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(COLUMNS)
            for lm in landmarks.iterator(chunk_size=2000):
                known = {lm.name, lm.name_ar, lm.name_en, lm.brand}
                others = [a.alias for a in lm.aliases.all() if a.alias not in known]
                writer.writerow([lm.area, lm.name, lm.name_ar, lm.name_en, ";".join(others),
                                 lm.brand, lm.category, lm.location.y, lm.location.x])
                count += 1
        self.stdout.write(self.style.SUCCESS(f"Exported {count} landmarks to {options['output']}"))
