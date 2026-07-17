import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    command: tuple[str, ...]


def run_python_script(
    script: str | Path,
    args: list[str],
    *,
    timeout_sec: float = 30.0,
) -> CommandResult:
    command = (sys.executable, str(script), *args)
    try:
        completed = subprocess.run(
            command,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired as exc:
        timeout_text = f"{timeout_sec:g}"
        stderr = _timeout_output(exc.stderr)
        if stderr:
            stderr = f"{stderr}\n"
        stderr = f"{stderr}python script timed out after {timeout_text} seconds"
        return CommandResult(
            ok=False,
            returncode=-1,
            stdout=_timeout_output(exc.stdout),
            stderr=stderr,
            command=command,
        )
    return CommandResult(
        ok=completed.returncode == 0,
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        command=command,
    )


def _timeout_output(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)
