"""An in-process stand-in for the E5 runtime, after news-recap's HashingEmbedder."""

import hashlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from lexiflux.language.book_chat.meaning.runtime import DIMENSIONS

NGRAM = 3
GATE_SECONDS = 30.0


def hashed_vector(text: str) -> np.ndarray:
    normalized = text.lower().strip().ljust(NGRAM)
    vector = np.zeros(DIMENSIONS, dtype=np.float32)
    for index in range(len(normalized) - NGRAM + 1):
        digest = hashlib.sha1(normalized[index : index + NGRAM].encode(), usedforsecurity=False)
        vector[int.from_bytes(digest.digest()[:4], "little") % DIMENSIONS] += 1.0
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm else vector


@dataclass
class HashingEmbedder:
    """Hashed character trigrams; records what it was asked and can wait at test gates."""

    calls: list[tuple[list[str], float]] = field(default_factory=list)
    prepared: int = 0
    # False: the runtime or model is missing until `prepare` installs it.
    present: bool = True
    download: bool = False
    download_gate: threading.Event | None = None
    # One gate per batch, in order; a batch without a gate runs at once.
    batch_gates: list[threading.Event] = field(default_factory=list)
    failure: BaseException | None = None
    fail_at_batch: int | None = None

    def installed(self) -> bool:
        return self.present

    def prepare(self, downloading: Callable[[], None]) -> None:
        self.prepared += 1
        if self.download or not self.present:
            downloading()
            if self.download_gate is not None:
                assert self.download_gate.wait(GATE_SECONDS), "the test never released a gate"
            if self.failure is not None and self.fail_at_batch == -1:
                raise self.failure
        self.present = True

    def embed(self, texts: list[str], timeout: float) -> np.ndarray:
        batch = len(self.calls)
        self.calls.append((list(texts), timeout))
        if batch < len(self.batch_gates):
            assert self.batch_gates[batch].wait(GATE_SECONDS), "the test never released a gate"
        if self.failure is not None and (self.fail_at_batch in (None, batch)):
            raise self.failure
        return np.stack([hashed_vector(text) for text in texts])

    def release_all(self) -> None:
        for gate in [self.download_gate, *self.batch_gates]:
            if gate is not None:
                gate.set()
