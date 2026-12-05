"""PW-24: import_osm reads an OSM file, keeps landmarks and places, and sets each landmark's area."""
import shutil
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from wen_api.models import Landmark, LandmarkAlias, Place
from wen_api.osm import read_osm
from wen_api.ranking import rank_landmarks
from wen_api.text import normalize_phrase

# A tiny map: 2 places, 3 landmarks (one drawn as a building outline), and things to skip
OSM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
  <node id="1" lat="33.8921" lon="35.5606" version="1">
    <tag k="place" v="suburb"/><tag k="name" v="الجديدة"/><tag k="name:en" v="Jdeideh"/>
  </node>
  <node id="2" lat="33.9808" lon="35.6178" version="1">
    <tag k="place" v="city"/><tag k="name" v="جونية"/><tag k="name:en" v="Jounieh"/>
  </node>
  <node id="10" lat="33.8925" lon="35.5610" version="1">
    <tag k="amenity" v="place_of_worship"/><tag k="name" v="كنيسة مار شربل"/>
    <tag k="name:en" v="St. Charbel Church"/><tag k="alt_name" v="Mar Charbel;Saint Charbel"/>
  </node>
  <node id="11" lat="33.9810" lon="35.6180" version="1">
    <tag k="shop" v="supermarket"/><tag k="name" v="Spinneys"/><tag k="brand" v="Spinneys"/>
  </node>
  <node id="12" lat="33.8930" lon="35.5620" version="1">
    <tag k="amenity" v="parking"/><tag k="name" v="Big Parking"/>
  </node>
  <node id="13" lat="33.8931" lon="35.5621" version="1">
    <tag k="shop" v="bakery"/>
  </node>
  <node id="14" lat="35.0000" lon="36.9000" version="1">
    <tag k="amenity" v="pharmacy"/><tag k="name" v="Far Away Pharmacy"/>
  </node>
  <node id="20" lat="33.8915" lon="35.5600" version="1"/>
  <node id="21" lat="33.8915" lon="35.5604" version="1"/>
  <node id="22" lat="33.8918" lon="35.5604" version="1"/>
  <node id="23" lat="33.8918" lon="35.5600" version="1"/>
  <way id="100" version="1">
    <nd ref="20"/><nd ref="21"/><nd ref="22"/><nd ref="23"/><nd ref="20"/>
    <tag k="amenity" v="school"/><tag k="name" v="Jdeideh Public School"/>
  </way>
</osm>
"""


class ImportOsmTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.file = self.tmp / "tiny.osm"
        self.file.write_text(OSM_XML, encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_import(self):
        call_command("import_osm", str(self.file), stdout=StringIO())

    def test_read_keeps_named_landmarks_and_places_only(self):
        data = read_osm(self.file)
        names = sorted(row["name"] for row in data.landmarks)
        self.assertEqual(names, ["Far Away Pharmacy", "Jdeideh Public School", "Spinneys", "كنيسة مار شربل"])
        self.assertEqual(sorted(p["name_en"] for p in data.places), ["Jdeideh", "Jounieh"])

    def test_building_outline_becomes_a_point_inside_it(self):
        school = next(r for r in read_osm(self.file).landmarks if r["name"] == "Jdeideh Public School")
        self.assertEqual(school["osm_id"], "a200")  # pyosmium area id = 2 x way id
        self.assertTrue(35.5600 < school["lon"] < 35.5604 and 33.8915 < school["lat"] < 33.8918)

    def test_import_sets_the_nearest_place_as_area(self):
        self.run_import()
        church = Landmark.objects.get(name="كنيسة مار شربل")
        self.assertEqual((church.area, church.area_ar), ("Jdeideh", "الجديدة"))
        self.assertEqual(Landmark.objects.get(name="Spinneys").area, "Jounieh")
        self.assertEqual(Place.objects.count(), 2)

    def test_far_from_every_place_has_no_area(self):
        self.run_import()
        self.assertEqual(Landmark.objects.get(name="Far Away Pharmacy").area, "")

    def test_alt_names_become_aliases(self):
        self.run_import()
        church = Landmark.objects.get(name="كنيسة مار شربل")
        aliases = set(church.aliases.values_list("alias", flat=True))
        self.assertTrue({"Mar Charbel", "St. Charbel Church"} <= aliases)
        # "Saint Charbel" normalises like "Mar Charbel", so it is not stored twice
        normalized = set(church.aliases.values_list("normalized", flat=True))
        self.assertIn(normalize_phrase("Saint Charbel"), normalized)

    def test_running_twice_replaces_instead_of_duplicating(self):
        self.run_import()
        self.run_import()
        self.assertEqual(Landmark.objects.filter(source="osm").count(), 4)
        self.assertEqual(LandmarkAlias.objects.filter(landmark__name="Spinneys").count(), 1)
        self.assertEqual(Place.objects.count(), 2)

    def test_ranking_understands_imported_areas(self):
        self.run_import()
        top = rank_landmarks("kanise mar charbel b jdeideh")
        self.assertEqual(top[0].landmark.name, "كنيسة مار شربل")
        self.assertEqual(top[0].features["area"], 1.0)
        # the Arabic name of the area works too
        top = rank_landmarks("spinneys", area="جونية")
        self.assertEqual(top[0].features["area"], 1.0)

    def test_missing_file_gives_a_clear_error(self):
        from django.core.management.base import CommandError
        with self.assertRaisesMessage(CommandError, "geofabrik"):
            call_command("import_osm", str(self.tmp / "nope.osm.pbf"), stdout=StringIO())
