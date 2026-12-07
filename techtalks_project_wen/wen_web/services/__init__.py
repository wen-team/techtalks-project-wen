"""Frontend integration layer.

Views call ``get_resolver()`` and ``get_repository()`` and nothing else, so the
storage and resolution backends can change without touching templates or views.

``settings.WEN_SERVICE_BACKEND``:
    "mock" (default)  Development only. Simulated resolver over a small hand-made
                      gazetteer, address cards kept in a JSON file under
                      ``settings.WEN_MOCK_DATA_DIR``. The UI labels this mode clearly.
``WEN_RESOLVER_BACKEND`` / ``WEN_REPOSITORY_BACKEND`` override it per part ("mock" or "db").
"""

from functools import lru_cache

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .base import AddressRepository, LandmarkResolver


def backend_name() -> str:
    return getattr(settings, "WEN_SERVICE_BACKEND", "mock")


def resolver_backend_name() -> str:
    return getattr(settings, "WEN_RESOLVER_BACKEND", backend_name())


def repository_backend_name() -> str:
    return getattr(settings, "WEN_REPOSITORY_BACKEND", backend_name())


def is_simulated() -> bool:
    return "mock" in (resolver_backend_name(), repository_backend_name())


@lru_cache(maxsize=1)
def get_resolver() -> LandmarkResolver:
    name = resolver_backend_name()
    if name == "mock":
        from .mock_resolver import MockLandmarkResolver

        return MockLandmarkResolver()
    if name == "db":
        from wen_api.resolver import DbLandmarkResolver

        return DbLandmarkResolver()
    raise ImproperlyConfigured(f"Unknown WEN_RESOLVER_BACKEND: {name!r}")


@lru_cache(maxsize=1)
def get_repository() -> AddressRepository:
    name = repository_backend_name()
    if name == "mock":
        from .mock_store import JsonFileAddressRepository

        return JsonFileAddressRepository(settings.WEN_MOCK_DATA_DIR)
    if name == "db":
        from wen_api.repository import DbAddressRepository

        return DbAddressRepository()
    raise ImproperlyConfigured(f"Unknown WEN_REPOSITORY_BACKEND: {name!r}")
