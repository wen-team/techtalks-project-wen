from django.contrib.gis.geos import Point
from django.test import TestCase

from wen_api.models import Landmark, LandmarkAlias
from wen_api.ranking import normalize, rank_landmarks


def make_landmark(name, area, category, lon, lat, aliases=()):
    """Create a landmark plus its aliases (its name is always an alias)."""
    landmark = Landmark.objects.create(
        name=name, area=area, category=category, location=Point(lon, lat, srid=4326)
    )
    for alias in {name, *aliases}:
        LandmarkAlias.objects.create(landmark=landmark, alias=alias, normalized=alias.lower())
    return landmark


class NormalizeTests(TestCase):
    def test_accents_punctuation_and_saint(self):
        self.assertEqual(normalize("Église Saint-Charbel"), "eglise mar charbel")
        self.assertEqual(normalize("St. Charbel"), "mar charbel")

    def test_arabic_diacritics_and_letters(self):
        self.assertEqual(normalize("رعيّة"), "رعيه")
        self.assertEqual(normalize("أحمد"), "احمد")


class RankLandmarksTests(TestCase):
    def setUp(self):
        self.church_hamra = make_landmark("كنيسة مار شربل", "Hamra", "amenity=place_of_worship",
                                          35.4823, 33.8963, ["Saint Charbel Church"])
        self.church_jdeideh = make_landmark("كنيسة مار شربل", "Jdeideh", "amenity=place_of_worship",
                                            35.5606, 33.8921, ["St. Charbel Church"])
        self.bakery = make_landmark("فرن مار شربل", "Jdeideh", "amenity=restaurant",
                                    35.5610, 33.8925, ["Forn Mar Charbel"])
        self.spinneys_hamra = make_landmark("Spinneys", "Hamra", "shop=supermarket", 35.4830, 33.8970)
        self.spinneys_jounieh = make_landmark("Spinneys", "Jounieh", "shop=supermarket", 35.6178, 33.9808)

    def test_category_word_prefers_the_church(self):
        top = rank_landmarks("kanise mar charbel")
        self.assertEqual(top[0].landmark.category, "amenity=place_of_worship")
        self.assertNotIn(self.bakery, [c.landmark for c in top[:2]])

    def test_area_given_picks_that_area(self):
        top = rank_landmarks("kanise mar charbel", area="Jdeideh")
        self.assertEqual(top[0].landmark, self.church_jdeideh)

    def test_area_written_in_the_text(self):
        top = rank_landmarks("kanise mar charbel jdeideh")
        self.assertEqual(top[0].landmark, self.church_jdeideh)

    def test_near_point_picks_the_closest(self):
        top = rank_landmarks("spinneys", near=Point(35.6170, 33.9800, srid=4326))
        self.assertEqual(top[0].landmark, self.spinneys_jounieh)

    def test_same_place_twice_is_shown_once(self):
        make_landmark("Spinneys", "Hamra", "shop=supermarket", 35.4831, 33.8971)  # ~15 m away
        top = rank_landmarks("spinneys", limit=5)
        hamra = [c for c in top if c.landmark.area == "Hamra"]
        self.assertEqual(len(hamra), 1)

    def test_unknown_text_returns_nothing(self):
        self.assertEqual(rank_landmarks("xyzzy qwerty"), [])

    def test_features_are_returned_for_ml_later(self):
        top = rank_landmarks("kanise mar charbel", area="Hamra")
        self.assertEqual(set(top[0].features), {"name", "category", "area", "distance"})
