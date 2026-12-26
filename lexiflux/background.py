"""Slow work that a request only starts: no time limit of a server or a browser ends it."""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.db import close_old_connections

logger = logging.getLogger(__name__)

WORKING = "working"
DONE = "done"
FAILED = "failed"

# Enough for a reader whose connection comes back; the result may be a large file.
KEEP_SECONDS = 15 * 60


@dataclass
class Job:
    id: str
    kind: str
    state: str = WORKING
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""


class Jobs:
    """The jobs of each user. The app names them, so a request sent twice starts one."""

    def __init__(
        self,
        in_background: bool = True,
        keep_results_seconds: float | None = None,
    ) -> None:
        """Either only the last job is kept, or each for a limited time after its end."""
        self.in_background = in_background
        self.keep_results_seconds = keep_results_seconds
        self._jobs: dict[int, dict[str, Job]] = {}
        self._lock = threading.Lock()

    def last(self, user_id: int) -> Job | None:
        with self._lock:
            return self._last(user_id)

    def _last(self, user_id: int) -> Job | None:
        return next(reversed(self._jobs.get(user_id, {}).values()), None)

    def get(self, user_id: int, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(user_id, {}).get(job_id)

    def forget(self, user_id: int, job_id: str) -> None:
        with self._lock:
            jobs = self._jobs.get(user_id, {})
            if job_id in jobs and jobs[job_id].state != WORKING:
                del jobs[job_id]

    def start(
        self,
        user_id: int,
        job_id: str,
        kind: str,
        work: Callable[[], dict[str, Any]],
    ) -> Job:
        """While another job of the user is under way, that one is returned and nothing starts."""
        with self._lock:
            jobs = self._jobs.setdefault(user_id, {})
            if job_id in jobs:
                return jobs[job_id]
            last = self._last(user_id)
            if last and last.state == WORKING:
                return last
            if self.keep_results_seconds is None:
                jobs.clear()
            job = jobs[job_id] = Job(job_id, kind)
        if self.in_background:
            name = f"lexiflux-{kind}"
            args = (user_id, job, work)
            threading.Thread(target=self._run, args=args, name=name, daemon=True).start()
        else:
            self._run(user_id, job, work)
        return job

    def _run(self, user_id: int, job: Job, work: Callable[[], dict[str, Any]]) -> None:
        try:
            close_old_connections()
            job.result = work()
            job.state = DONE
        except Exception as error:  # noqa: BLE001 - whoever waits for the job is told.
            # A ValueError says to the user what to do.
            logger.warning(
                "The job `%s` failed: %s",
                job.kind,
                error,
                exc_info=not isinstance(error, ValueError),
            )
            job.error = str(error) or type(error).__name__
            job.state = FAILED
        finally:
            close_old_connections()
        if self.keep_results_seconds is not None:
            timer = threading.Timer(self.keep_results_seconds, self.forget, (user_id, job.id))
            timer.daemon = True
            timer.start()
