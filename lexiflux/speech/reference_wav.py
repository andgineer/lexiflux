import io
import struct
import wave

MAX_REFERENCE_BYTES = 8 * 1024 * 1024
MIN_WAV_BYTES = 44
PCM_SAMPLE_WIDTH = 2
MIN_SAMPLE_RATE = 8_000
MAX_SAMPLE_RATE = 48_000


def pcm_wav(pcm: bytes, sample_rate: int) -> bytes:
    if len(pcm) % PCM_SAMPLE_WIDTH:
        raise ValueError("reference audio is incomplete")
    size = len(pcm)
    return b"".join(
        [
            b"RIFF",
            struct.pack("<I", 36 + size),
            b"WAVEfmt ",
            struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16),
            b"data",
            struct.pack("<I", size),
            pcm,
        ],
    )


def validate_wav(raw: bytes, sample_rate: int | None = None) -> None:
    if not MIN_WAV_BYTES < len(raw) <= MAX_REFERENCE_BYTES:
        raise ValueError("reference size is invalid")
    try:
        with wave.open(io.BytesIO(raw)) as wav:
            if (
                wav.getnchannels() != 1
                or wav.getsampwidth() != PCM_SAMPLE_WIDTH
                or wav.getnframes() == 0
            ):
                raise ValueError("reference must be nonempty mono 16-bit WAV")
            rate = wav.getframerate()
            if not MIN_SAMPLE_RATE <= rate <= MAX_SAMPLE_RATE or (
                sample_rate is not None and rate != sample_rate
            ):
                raise ValueError("reference sample rate is invalid")
            if len(wav.readframes(wav.getnframes())) != wav.getnframes() * PCM_SAMPLE_WIDTH:
                raise ValueError("reference audio is incomplete")
    except (wave.Error, EOFError) as error:
        raise ValueError("reference is not a complete PCM WAV") from error
