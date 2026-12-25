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
_LISTEN_AGAIN_S = 10.0
_LOAD_AGAIN_S = 240.0  # well within the time that Ollama keeps the model


class Background:
    """Runs the worker, the bot's listener and what keeps the model loaded, and knows whether the
    worker is still alive."""

    def __init__(self, office: Office) -> None:
        self._office = office
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._loop, name="worker")
        # Waits for Telegram most of the time, so it must not keep the process from stopping.
        self._listener = threading.Thread(target=self._listen, name="listener", daemon=True)
        # The same goes for a model that takes minutes to load.
        self._loader = threading.Thread(target=self._keep_the_model, name="loader", daemon=True)
        self._last_success: float | None = None

    def start(self) -> None:
        self._worker.start()
        if self._office.listens:
            self._listener.start()
            self._loader.start()

    def stop(self) -> None:
        self._stop.set()
        self._worker.join()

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

    def _listen(self) -> None:
        while not self._stop.is_set():
            try:
                self._office.listen_once()
            except Exception:  # Telegram keeps the messages until they are read
                if not self._stop.is_set():
                    log.exception("cannot read what people write to the bot")
                self._stop.wait(_LISTEN_AGAIN_S)

    def _keep_the_model(self) -> None:
        while not self._stop.is_set():
            try:
                self._office.load_model()
            except Exception:  # without the model the words in support.yaml decide
                if not self._stop.is_set():
                    log.exception("the model was not loaded")
            self._stop.wait(_LOAD_AGAIN_S)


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
