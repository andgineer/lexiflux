import hashlib
import json
from pathlib import Path

from tests.executables import python_program

LOCALE_CODES = {"en": "en_US", "de": "de_DE"}


def voice_setup(
    tmp_path: Path,
    mode: str = "success",
    version: str = "1.8.0",
    languages: tuple[str, ...] = ("en",),
) -> Path:
    executable = python_program(
        tmp_path / "fake-piper",
        f"""import sys, time
if '-c' in sys.argv:
    print({version!r})
elif {mode!r} == 'timeout':
    time.sleep(60)
elif {mode!r} == 'stderr':
    sys.stderr.write('failure')
elif {mode!r} == 'large-stderr':
    sys.stderr.write('x' * 2048)
elif {mode!r} == 'large':
    sys.stdout.buffer.write(b'x' * 2048)
elif {mode!r} == 'success':
    sys.stdout.buffer.write(b'\\x01\\x00' * 100)
""",
    )
    voices = {}
    for language in languages:
        model = tmp_path / f"{language}.onnx"
        config = tmp_path / f"{language}.onnx.json"
        model.write_bytes(f"{language} model".encode())
        code = LOCALE_CODES[language]
        config.write_text(
            json.dumps({"language": {"code": code}, "audio": {"sample_rate": 22_050}}),
            encoding="utf-8",
        )
        voices[language] = {
            "model": str(model),
            "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
            "config": str(config),
            "config_sha256": hashlib.sha256(config.read_bytes()).hexdigest(),
            "voice": f"test-{language}",
            "locale": code.replace("_", "-"),
        }
    voice = tmp_path / "piper-voice.json"
    voice.write_text(
        json.dumps({"executable": str(executable), "runtime_version": "1.8.0", "voices": voices}),
        encoding="utf-8",
    )
    return voice
