"""Local query semantics which the external wire profile cannot preserve."""

from django.conf import settings

from documents.search._errors import SearchQueryError


def public_query_configuration_supported():
    # Tantivy expands automatic fuzzy terms using fuzzy-prefix queries. SEARCH's
    # explicit fuzzy terms have different semantics; enabling one must never
    # silently substitute the other, even if the wire schema is compatible.
    return settings.ADVANCED_FUZZY_SEARCH_THRESHOLD is None


def require_public_query_configuration():
    if not public_query_configuration_supported():
        raise SearchQueryError(
            "Automatic advanced fuzzy search requires the legacy search backend.",
        )
