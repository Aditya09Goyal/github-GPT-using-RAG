import logging
import sys

from app.core.errors import RequestIdFilter


def setup_logging(level: str = "INFO") -> None:
    """
    Configures root logging for the whole app.
    Call this once, at startup — before anything else runs.
    Every line carries the request id (or "-" outside a request), so one failing request
    can be followed through the logs: grep for the id the user saw.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RequestIdFilter())
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(request_id)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[handler],
    )

    # Quiet down noisy third-party libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("sentence_transformers").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """
    Standard way to get a logger in any module:
        logger = get_logger(__name__)
    """
    return logging.getLogger(name)
