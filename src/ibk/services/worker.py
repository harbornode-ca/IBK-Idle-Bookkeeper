"""Runs statement analysis in a background thread, one statement at a time."""

from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path

from ibk.db import connect
from ibk.services import statements
from ibk.services.extraction import Extractor
from ibk.services.matching import AIServices

log = logging.getLogger(__name__)
_STOP = None


class Worker:
    def __init__(
        self,
        database_path: Path,
        extractor: Extractor | None,
        unavailable_reason: str,
        inline: bool = False,
        ai: AIServices | None = None,
    ):
        self.database_path = database_path
        self.extractor = extractor
        self.unavailable_reason = unavailable_reason
        self.ai = ai
        self.inline = inline
        self._queue: queue.Queue[int | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.inline or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="ibk-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:
            return
        self._queue.put(_STOP)
        self._thread.join(timeout=10)
        self._thread = None

    def submit(self, statement_id: int) -> None:
        if self.inline:
            self._run(statement_id)
        else:
            self._queue.put(statement_id)

    def _loop(self) -> None:
        while True:
            statement_id = self._queue.get()
            if statement_id is _STOP:
                return
            self._run(statement_id)

    def _run(self, statement_id: int) -> None:
        conn = connect(self.database_path)
        try:
            statements.process(conn, statement_id, self.extractor, self.unavailable_reason, self.ai)
        except Exception:
            log.exception("Worker failed on statement %s", statement_id)
        finally:
            conn.close()
