"""Answer: when will this order arrive, and which date is safe to promise? Uses no data libraries."""

from pathlib import Path

from delivery_promise.settings import RELEASE_DIR


def create_app(release_dir: Path = RELEASE_DIR):
    """FastAPI app with POST /api/promise and GET /api/examples, /api/report, /api/health.

    The release files are read once, when the app starts.
    """
    raise NotImplementedError
