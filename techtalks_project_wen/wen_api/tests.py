import shutil
import tempfile

from django.contrib.gis.geos import Point
from django.test import TestCase, override_settings

# Import the module, not the class: otherwise Django would also run FlowTests from here.
import wen_web.tests as web_tests
from wen_api.models import Landmark, LandmarkAlias
from wen_api.resolver import DbLandmarkResolver
from wen_api.text import normalize_phrase
from wen_web.services import get_repository


@override_settings(WEN_REPOSITORY_BACKEND="db")
class DbFlowTests(web_tests.FlowTests):
    """The whole frontend flow again, with the real PostgreSQL repository instead of the JSON mock."""

    def setUp(self):
        self.media_tmp = tempfile.mkdtemp()
        self.media_override = override_settings(WEN_MEDIA_DIR=self.media_tmp)
        self.media_override.enable()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.media_override.disable()
        shutil.rmtree(self.media_tmp, ignore_errors=True)

    def test_uses_the_database_repository(self):
        self.assertEqual(type(get_repository()).__name__, "DbAddressRepository")


def make_landmark(name, name_ar, area, lat, lng, aliases, category="amenity=place_of_worship"):
    landmark = Landmark.objects.create(
        name=name, name_ar=name_ar, name_en=name, category=category, area=area,
        location=Point(lng, lat, srid=4326), source="test",
    )
    seen = set()
    for alias in aliases:
        key = normalize_phrase(alias)
        if key and key not in seen:
            seen.add(key)
            LandmarkAlias.objects.create(landmark=landmark, alias=alias, normalized=key)
    return landmark


class DbResolverTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.church = make_landmark(
            "Mar Elias Church", "كنيسة مار الياس", "Hamra", 33.8873, 35.4867,
            ["Mar Elias Church", "كنيسة مار الياس", "kenise mar elias"],
        )
        cls.other = make_landmark(
            "Saint Charbel Church", "كنيسة مار شربل", "Jdeideh", 33.8921, 35.5606,
            ["Saint Charbel Church", "كنيسة مار شربل", "kenise mar charbel"],
        )

    def setUp(self):
        self.resolver = DbLandmarkResolver()

    def test_english_arabic_and_arabizi_find_the_same_landmark(self):
        for text in (
            "After Mar Elias church, second right",
            "بعد كنيسة مار الياس",
            "jamb kenise mar elias, tabe2 3",
        ):
            with self.subTest(text=text):
                result = self.resolver.resolve(text)
                self.assertEqual(result.candidates[0].landmark.id, str(self.church.id))
                self.assertFalse(result.simulated)

    def test_similar_generic_words_do_not_cross_match(self):
        result = self.resolver.resolve("After Mar Elias church, second right")
        self.assertEqual([c.landmark.id for c in result.candidates], [str(self.church.id)])

    def test_unknown_place_returns_no_candidates(self):
        self.assertEqual(self.resolver.resolve("behind my grandmother's house").candidates, [])

    def test_get_landmark(self):
        self.assertEqual(self.resolver.get_landmark(str(self.church.id)).name, "Mar Elias Church")
        self.assertIsNone(self.resolver.get_landmark("mar-elias-church"))  # old mock ids are not valid
        self.assertIsNone(self.resolver.get_landmark("999999"))

    def test_near_breaks_ties_between_branches(self):
        far = make_landmark("Spinneys", "سبينيس", "Jounieh", 33.98, 35.61, ["Spinneys"], "shop=supermarket")
        close = make_landmark("Spinneys", "سبينيس", "Hamra", 33.90, 35.48, ["Spinneys"], "shop=supermarket")
        result = self.resolver.resolve("next to Spinneys", near=(33.8995, 35.4801))
        self.assertEqual(result.candidates[0].landmark.id, str(close.id))
        self.assertEqual({c.landmark.id for c in result.candidates}, {str(far.id), str(close.id)})