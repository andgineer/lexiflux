"""Fake command-line programs that run Python source on every platform the tests run on."""

import io
import os
import platform
import subprocess
import sys
import zipfile
from importlib.resources import files
from pathlib import Path


def python_program(path: Path, source: str) -> Path:
    """An executable at *path* running *source*; on Windows a native ``.exe`` like installed CLIs.

    Inside the program, ``sys.argv[0]`` names it; ``__file__`` does not on Windows.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        path.chmod(0o755)
        return path
    # pip's console-script launcher: the .exe runs the shebang's Python on the zip appended to it.
    launcher = "t64-arm.exe" if platform.machine().upper() == "ARM64" else "t64.exe"
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("__main__.py", source)
    program = path if path.suffix.lower() == ".exe" else path.with_name(f"{path.name}.exe")
    program.write_bytes(
        (files("distlib") / launcher).read_bytes()
        # Real CLIs write UTF-8; Python on Windows would otherwise write its ANSI code page.
        + f'#!"{sys.executable}" -X utf8\r\n'.encode()
        + archive.getvalue()
    )
    return program


def process_running(pid: int) -> bool:
    if sys.platform == "win32":
        # os.kill(pid, 0) would terminate the process on Windows.
        listed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return f'"{pid}"' in listed
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
