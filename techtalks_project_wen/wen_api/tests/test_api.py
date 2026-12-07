import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from wen_api.tests.test_resolver import make_landmark
from wen_web.services import get_repository, get_resolver
from wen_web.services.types import Pin

from wen_api.tests import make_landmark


@override_settings(WEN_REPOSITORY_BACKEND="db", WEN_RESOLVER_BACKEND="db")
class ApiTests(TestCase):
    def setUp(self):
        self.media_tmp = tempfile.mkdtemp()
        self.media_override = override_settings(WEN_MEDIA_DIR=self.media_tmp)
        self.media_override.enable()
        cache.clear()  # the throttle counters live in the cache
        get_repository.cache_clear()
        get_resolver.cache_clear()

        User = get_user_model()
        self.user = User.objects.create_user("ana", password="pw12345678")
        self.other = User.objects.create_user("omar", password="pw12345678")
        self.church = make_landmark(
            "Mar Elias Church", "كنيسة مار الياس", "Hamra", 33.8873, 35.4867,
            ["Mar Elias Church", "كنيسة مار الياس", "kenise mar elias"],
        )
        repo = get_repository()
        card = repo.create(
            self.user.id,
            {
                "title": "Home",
                "description": "After Mar Elias church, second building",
                "language": "en",
                "landmark": get_resolver().get_landmark(str(self.church.id)),
                "pin": Pin(lat=33.8873, lng=35.4867, source="landmark"),
                "match_quality": "strong",
                "floor": "3",
            },
            photos=[],
        )
        self.card = repo.issue_link(self.user.id, card.id, 24)
        self.token = self.card.link.token

    def tearDown(self):
        self.media_override.disable()
        shutil.rmtree(self.media_tmp, ignore_errors=True)
        get_repository.cache_clear()
        get_resolver.cache_clear()

    def post(self, url, data, **headers):
        return self.client.post(url, data=data, content_type="application/json", headers=headers)

    # ------------------------------------------------------------- resolve
    def test_resolve_finds_the_landmark(self):
        response = self.post(reverse("api_resolve"), {
                             "text": "next to Mar Elias church"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["candidates"][0]["landmark"]["id"], str(self.church.id))

    def test_resolve_validates_input(self):
        url = reverse("api_resolve")
        for payload in ({}, {"text": "   "}, {"text": "x" * 1001}, {"text": "ok", "lat": "abc", "lng": 1}):
            with self.subTest(payload=payload):
                response = self.post(url, payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json())

    # ------------------------------------------------------- driver reads card
    def test_driver_reads_card_without_private_fields(self):
        response = self.client.get(reverse("api_card", args=[self.token]))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["title"], "Home")
        self.assertEqual(data["floor"], "3")
        self.assertNotIn("owner_id", data)
        self.assertNotIn("events", data)
        self.assertIn("no-store", response["Cache-Control"])

    def test_unknown_token_is_404(self):
        response = self.client.get(
            reverse("api_card", args=["not-a-real-token"]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"], "link_unavailable")

    # --------------------------------------------------------------- delivery
    def test_delivery_requires_an_idempotency_key(self):
        response = self.post(reverse("api_delivered", args=[self.token]), {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_idempotency_key")

    def test_delivery_is_idempotent_and_then_the_link_dies(self):
        url = reverse("api_delivered", args=[self.token])
        first = self.post(url, {}, **{"Idempotency-Key": "retry-key-0001"})
        # lost response, driver retries
        again = self.post(url, {}, **{"Idempotency-Key": "retry-key-0001"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(first.json()["delivered_at"],
                         again.json()["delivered_at"])

        different = self.post(
            url, {}, **{"Idempotency-Key": "another-key-0002"})
        self.assertEqual(different.status_code, 410)
        self.assertEqual(different.json()["state"], "delivered")

        after = self.client.get(reverse("api_card", args=[self.token]))
        # PRD: link is dead once delivered
        self.assertEqual(after.status_code, 410)
        deliveries = [e for e in get_repository().get_by_token(
            self.token).events if e.type == "delivered"]
        self.assertEqual(len(deliveries), 1)  # the retry did not count twice

    # ------------------------------------------------------ R3 location check
    def test_location_check(self):
        url = reverse("api_location_check", args=[self.card.id])
        self.assertEqual(self.post(
            # not logged in
            url, {"lat": 33.8873, "lng": 35.4867}).status_code, 403)

        self.client.force_login(self.user)
        near = self.post(url, {"lat": 33.8875, "lng": 35.4868}).json()
        self.assertFalse(near["far_from_card"])
        far = self.post(
            url, {"lat": 34.4367, "lng": 35.8497}).json()  # Tripoli
        self.assertTrue(far["far_from_card"])
        self.assertGreater(far["distance_m"], 50000)
        self.assertEqual(
            self.post(url, {"lat": 999, "lng": 1}).status_code, 400)

    def test_location_check_of_someone_elses_card_is_404(self):
        self.client.force_login(self.other)
        response = self.post(reverse("api_location_check", args=[
                             self.card.id]), {"lat": 33.8, "lng": 35.4})
        self.assertEqual(response.status_code, 404)
