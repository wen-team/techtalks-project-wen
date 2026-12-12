"""export_landmarks writes the DB landmarks to the CSV the NLP data generator reads."""
import csv
import tempfile
from io import StringIO
from pathlib import Path

from django.contrib.gis.geos import Point
from django.core.management import call_command
from django.test import TestCase

from wen_api.models import Landmark, LandmarkAlias


class ExportLandmarksTests(TestCase):
    def test_export(self):
        lm = Landmark.objects.create(
            name="كنيسة مار شربل", name_en="St. Charbel Church", category="amenity=place_of_worship",
            area="Jdeideh", location=Point(35.5606, 33.8921, srid=4326),
        )
        for alias in ["كنيسة مار شربل", "St. Charbel Church", "Mar Charbel"]:
            LandmarkAlias.objects.create(landmark=lm, alias=alias, normalized=alias.lower())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "landmarks.csv"
            call_command("export_landmarks", output=str(path), stdout=StringIO())
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["name_en"], "St. Charbel Church")
        self.assertEqual(row["area"], "Jdeideh")
        self.assertEqual(row["alt_name"], "Mar Charbel")  # only the aliases not already in a column
        self.assertAlmostEqual(float(row["lat"]), 33.8921)
