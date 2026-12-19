import platform
import sys

MIN_MACOS_MAJOR = 14


def supports_native_speech() -> bool:
    """A Mac that can run Qwen and StyleTTS2; every other host uses Piper."""
    macos_major = platform.mac_ver()[0].partition(".")[0]
    # The runtimes use lexiflux's private 3.13, so lexiflux's own Python version does not matter.
    return (
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and macos_major.isdecimal()
        and int(macos_major) >= MIN_MACOS_MAJOR
    )
