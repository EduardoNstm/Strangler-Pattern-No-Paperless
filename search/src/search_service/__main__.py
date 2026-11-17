import logging

import uvicorn
from pydantic import ValidationError

from search_service.app import create_app
from search_service.config import Settings
from search_service.logging import configure_logging


def main() -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        configure_logging("ERROR")
        fields = ", ".join(
            ".".join(str(part) for part in error["loc"])
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        )
        logging.getLogger(__name__).error("Invalid configuration fields: %s", fields)
        raise SystemExit(2) from None

    configure_logging(settings.log_level)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        timeout_graceful_shutdown=settings.shutdown_timeout_seconds,
        timeout_keep_alive=settings.keep_alive_timeout_seconds,
    )


if __name__ == "__main__":
    main()
