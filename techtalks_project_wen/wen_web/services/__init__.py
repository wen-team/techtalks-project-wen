"""Frontend integration layer.

Views call ``get_resolver()`` and ``get_repository()`` and nothing else, so the
storage and resolution backends can change without touching templates or views.

``settings.WEN_SERVICE_BACKEND``:
    "mock" (default)  Development only. Simulated resolver over a small hand-made
                      gazetteer, address cards kept in a JSON file under
                      ``settings.WEN_MOCK_DATA_DIR``. The UI labels this mode clearly.
``WEN_RESOLVER_BACKEND`` / ``WEN_REPOSITORY_BACKEND`` override it per part ("mock" or "db").
``WEN_NLP_BACKEND``: where landmark NER runs (see services/nlp.py and nlp_jobs.py):
    "mock" (default)  simulated model, no network.
    "http"            the NLP service (wen_nlp/service.py) at ``WEN_NLP_URL``.
``WEN_MOCK_NLP_DELAY``: seconds the mock NER takes, to try the loading state.
"""

from functools import lru_cache

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .base import AddressRepository, LandmarkResolver
from .nlp import LandmarkNER
from .nlp_jobs import NerJobBackend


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


def nlp_backend_name() -> str:
    return getattr(settings, "WEN_NLP_BACKEND", "mock")


@lru_cache(maxsize=1)
def get_ner_predictor() -> LandmarkNER:
    """Landmark NER with the same output as wen_nlp's LandmarkNERPredictor.predict()."""
    name = nlp_backend_name()
    if name == "mock":
        from .nlp import MockLandmarkNERPredictor

        return MockLandmarkNERPredictor(delay_seconds=getattr(settings, "WEN_MOCK_NLP_DELAY", 0))
    if name == "http":
        from .nlp import HttpLandmarkNERPredictor

        return HttpLandmarkNERPredictor(settings.WEN_NLP_URL, timeout=settings.WEN_NLP_TIMEOUT)
    raise ImproperlyConfigured(f"Unknown WEN_NLP_BACKEND: {name!r}")


@lru_cache(maxsize=1)
def get_ner_jobs() -> NerJobBackend:
    """Background NER jobs: what the browser's loading state polls."""
    name = nlp_backend_name()
    if name == "mock":
        from .nlp_jobs import MockNerJobs

        return MockNerJobs(delay_seconds=getattr(settings, "WEN_MOCK_NLP_DELAY", 0))
    if name == "http":
        from .nlp_jobs import PredictorJobs

        return PredictorJobs(get_ner_predictor())
    raise ImproperlyConfigured(f"Unknown WEN_NLP_BACKEND: {name!r}")
