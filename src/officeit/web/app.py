"""The web service, with the worker running beside it."""

import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from officeit import __version__
from officeit.web.routes import open_routes, token_routes
from officeit.wiring import Office

log = logging.getLogger(__name__)

_PAUSE_S = 1.0
_STALLED_AFTER_S = 120.0


class Background:
    """Runs the worker and knows whether it is still alive."""

    def __init__(self, office: Office) -> None:
        self._office = office
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="worker")
        self._last_success: float | None = None

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    @property
    def working(self) -> bool:
        """Whether a round has succeeded lately. A new version that cannot do one is not healthy."""
        last = self._last_success
        return last is not None and time.monotonic() - last < _STALLED_AFTER_S

    def _loop(self) -> None:
        while not self._stop.wait(_PAUSE_S):
            try:
                self._office.work_once()
            except Exception:  # a failed round is logged, and the next one tries again
                log.exception("worker round failed")
            else:
                self._last_success = time.monotonic()


def create_app(office: Office, *, background: bool = True) -> FastAPI:
    """`background=False` leaves the work to the caller, which is what tests want."""
    office.settings.secret("hook_token")  # refuse to start without it
    worker = Background(office)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if background:
            worker.start()
        yield
        if background:
            worker.stop()

    app = FastAPI(title="office-it-lab", version=__version__, lifespan=lifespan, openapi_url=None)
    app.state.office = office
    app.include_router(open_routes)
    app.include_router(token_routes)

    @app.get("/health")
    def health() -> dict[str, object]:
        if background and not worker.working:
            raise HTTPException(503, "the background work is not getting done; see the log")
        return {"version": __version__, "waiting": office.store.jobs.waiting()}

    return app
