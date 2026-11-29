import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage


class PrivateStorage(FileSystemStorage):
    """Card photos and voice notes. Never served by a URL: only through views that check access.

    The folder is read from settings every time, so tests can point it at a temp folder.
    """

    @property
    def base_location(self):
        return str(settings.WEN_MEDIA_DIR)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):
        raise ValueError("Private media has no public URL")