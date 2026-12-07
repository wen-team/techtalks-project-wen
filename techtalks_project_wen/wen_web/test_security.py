from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from wen_web.constants import MAX_PHOTO_BYTES, MAX_VOICE_BYTES
from wen_web.forms import _check_photos, _check_voice


class SecurityRegressionTests(TestCase):
    def test_login_requires_csrf(self):
        response = Client(enforce_csrf_checks=True).post(
            reverse("web:login"), {"username": "test@example.com", "password": "invalid"}
        )
        self.assertEqual(response.status_code, 403)

    def test_registration_requires_csrf(self):
        response = Client(enforce_csrf_checks=True).post(reverse("web:register"), {})
        self.assertEqual(response.status_code, 403)

    def test_invalid_photo_type(self):
        upload = SimpleUploadedFile("test.txt", b"text", content_type="text/plain")
        with self.assertRaises(ValidationError):
            _check_photos([upload])

    def test_oversized_photo(self):
        upload = SimpleUploadedFile("test.jpg", b"x", content_type="image/jpeg")
        upload.size = MAX_PHOTO_BYTES + 1
        with self.assertRaises(ValidationError):
            _check_photos([upload])

    def test_invalid_voice_type(self):
        upload = SimpleUploadedFile("test.txt", b"text", content_type="text/plain")
        with self.assertRaises(ValidationError):
            _check_voice(upload)

    def test_oversized_voice(self):
        upload = SimpleUploadedFile("test.wav", b"x", content_type="audio/wav")
        upload.size = MAX_VOICE_BYTES + 1
        with self.assertRaises(ValidationError):
            _check_voice(upload)
