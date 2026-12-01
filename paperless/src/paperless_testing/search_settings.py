"""Settings for the isolated SEARCH runner, never for a running application."""

import os

from django.core.exceptions import ImproperlyConfigured

from paperless.settings import *  # noqa: F403
from paperless.settings import _CHANNELS_REDIS_URL  # noqa: F401

if not os.environ.get("SEARCH_TEST_RUN_ID"):
    raise ImproperlyConfigured(
        "Use scripts/test-search-integration.sh for these settings.",
    )

DATABASES["default"]["TEST"] = {  # noqa: F405
    "NAME": "test_search_" + os.environ["SEARCH_TEST_RUN_ID"],
}
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"
CELERY_TASK_DEFAULT_QUEUE = "search-test-" + os.environ["SEARCH_TEST_RUN_ID"]
CELERY_TASK_ALWAYS_EAGER = False
CELERY_TASK_STORE_EAGER_RESULT = False
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = False
CELERY_BEAT_SCHEDULE = {}
