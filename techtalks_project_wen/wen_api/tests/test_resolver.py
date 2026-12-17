import shutil
import tempfile
from unittest import mock

# Import the module, not the class: otherwise Django would also run FlowTests from here.
import wen_web.tests as web_tests
from django.contrib.gis.geos import Point
from django.test import TestCase, override_settings
from wen_web.services import get_repository

from wen_api.models import Landmark, LandmarkAlias
from wen_api.resolver import DbLandmarkResolver
from wen_api.text import normalize_phrase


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

class ResolveMentionTests(TestCase):
    """The NER found a landmark name: rank it with name, category, area and distance (rank_landmarks)."""

    @classmethod
    def setUpTestData(cls):
        aliases = ["Saint Charbel Church", "كنيسة مار شربل", "kenise mar charbel"]
        cls.hamra = make_landmark("Saint Charbel Church", "كنيسة مار شربل", "Hamra", 33.8960, 35.4820, aliases)
        cls.jdeideh = make_landmark("Saint Charbel Church", "كنيسة مار شربل", "Jdeideh", 33.8921, 35.5606, aliases)

    def setUp(self):
        self.resolver = DbLandmarkResolver()

    def test_the_area_can_be_anywhere_in_the_text(self):
        for area, expected in (("Jdeideh", self.jdeideh), ("Hamra", self.hamra)):
            with self.subTest(area=area):
                text = f"ba3d kenise mar charbel, tene share3 3al yamin, b {area}"
                candidates = self.resolver.resolve_mention("kenise mar charbel", text)
                self.assertEqual(candidates[0].landmark.id, str(expected.id))
                self.assertEqual(candidates[0].matched_text, "kenise mar charbel")
                self.assertEqual(candidates[0].quality, "strong")

    def test_near_picks_the_closest_branch(self):
        candidates = self.resolver.resolve_mention("kenise mar charbel", near=(33.8962, 35.4822))
        self.assertEqual(candidates[0].landmark.id, str(self.hamra.id))

    def test_the_area_centre_counts_when_landmarks_have_a_smaller_area(self):
        from wen_api.models import Place

        Place.objects.create(name="الأشرفية", name_en="Achrafieh", kind="suburb",
                             location=Point(35.5200, 33.8880, srid=4326))
        far = make_landmark("Spinneys", "سبينيس", "Maameltein", 34.0009, 35.6480, ["Spinneys"], "shop=supermarket")
        near = make_landmark("Spinneys", "سبينيس", "Mar Mitr", 33.8848, 35.5186, ["Spinneys"], "shop=supermarket")
        candidates = self.resolver.resolve_mention("Spinneys Achrafieh", "ana 7ad Spinneys Achrafieh")
        self.assertEqual(candidates[0].landmark.id, str(near.id))
        self.assertIn(str(far.id), [c.landmark.id for c in candidates])

    def test_a_category_word_before_the_mention_counts(self):
        for _ in range(2):  # a camp both before and after the church, so row order can't decide
            make_landmark("Mar Elias Camp", "مخيم مار الياس", "Mar Elias", 33.8740, 35.4930,
                          ["Mar Elias Camp", "mar elias"], category="landuse=residential")
            make_landmark("Mar Elias Church", "كنيسة مار الياس", "Mar Elias", 33.8745, 35.4925,
                          ["Mar Elias Church", "mar elias"])
        candidates = self.resolver.resolve_mention("mar elias", "ba3d kanisit mar elias, tene share3")
        # the same name twice within 150 m is shown once
        self.assertEqual([c.landmark.name for c in candidates], ["Mar Elias Church", "Mar Elias Camp"])

    def test_unknown_mention(self):
        self.assertEqual(self.resolver.resolve_mention("beit sitte", "wara beit sitte"), [])


@override_settings(WEN_RESOLVER_BACKEND="db", WEN_NLP_BACKEND="mock")
class NerSpanLookupTests(TestCase):
    """resolve_payload: a landmark the NER found but the full-text matcher missed is looked up on its own."""

    TEXT = "ba3d kenise mar charbel b Jdeideh"

    @classmethod
    def setUpTestData(cls):
        cls.church = make_landmark(
            "Saint Charbel Church", "كنيسة مار شربل", "Jdeideh", 33.8921, 35.5606,
            ["Saint Charbel Church", "kenise mar charbel"],
        )

    def setUp(self):
        from wen_web.services import get_resolver

        get_resolver.cache_clear()
        self.addCleanup(get_resolver.cache_clear)

    def outcome(self):
        from wen_web.views.public import NlpOutcome

        tokens = self.TEXT.split()
        tags = ["O", "B-LANDMARK", "I-LANDMARK", "I-LANDMARK", "O", "O"]
        landmarks = [{"text": "kenise mar charbel", "start_token": 1, "end_token": 4}]
        return NlpOutcome({"text": self.TEXT, "tokens": tokens, "tags": tags, "landmarks": landmarks})

    def test_the_ner_span_is_placed_when_the_full_text_match_misses(self):
        from wen_web.services.types import Resolution
        from wen_web.views.public import resolve_payload

        missed = Resolution(text=self.TEXT, language="arabizi", candidates=[], hints={}, simulated=False)
        with mock.patch.object(DbLandmarkResolver, "resolve", return_value=missed):
            payload = resolve_payload(self.TEXT, self.outcome())
        self.assertEqual(payload["primary_landmark"]["landmark_id"], str(self.church.id))
        self.assertEqual(payload["primary_landmark"]["text"], "kenise mar charbel")
        self.assertEqual([c["landmark"]["id"] for c in payload["candidates"]], [str(self.church.id)])

    def test_matches_outside_the_ner_landmarks_are_dropped(self):
        from wen_web.views.public import NlpOutcome, resolve_payload

        make_landmark("Cafe", "مقهى", "Bater", 33.6052, 35.6180, ["Cafe"], "amenity=cafe")
        text = "jamb AUB main gate, ana bel cafe"
        tokens = ["jamb", "AUB", "main", "gate", ",", "ana", "bel", "cafe"]
        tags = ["O", "B-LANDMARK", "O", "O", "O", "O", "O", "O"]
        nlp = NlpOutcome({"text": text, "tokens": tokens, "tags": tags,
                          "landmarks": [{"text": "AUB", "start_token": 1, "end_token": 2}]})
        payload = resolve_payload(text, nlp)
        self.assertEqual(payload["candidates"], [])  # not the "cafe" in Bater
        self.assertEqual(payload["primary_landmark"]["text"], "AUB")
        self.assertIsNone(payload["primary_landmark"]["landmark_id"])
