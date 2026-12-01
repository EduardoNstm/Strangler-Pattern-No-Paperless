"""Opt-in process integration: real PostgreSQL, Redis and SEARCH, never eager."""

import os

from django.core.exceptions import ImproperlyConfigured

from paperless.settings import *  # noqa: F403

if os.environ.get("SEARCH_DELIVERY_LIVE") != "1":
    raise ImproperlyConfigured("Use scripts/test_search_delivery.py.")
if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":  # noqa: F405
    raise ImproperlyConfigured("Delivery tests require PostgreSQL.")
if not CELERY_BROKER_URL.startswith(("redis://", "rediss://")):  # noqa: F405
    raise ImproperlyConfigured("Delivery tests require a real Redis broker.")

DATABASES["default"]["TEST"] = {"NAME": "test_search_delivery"}  # noqa: F405
CELERY_TASK_ALWAYS_EAGER = False
CELERY_TASK_STORE_EAGER_RESULT = False
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 3600}
CELERY_BEAT_SCHEDULE = {
    "Recover pending external search": {
        "task": "documents.tasks.recover_search_index",
        "schedule": 1.0,
        "options": {"queue": "search_index_events"},
    },
}
