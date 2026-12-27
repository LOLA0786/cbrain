"""The text of a PDF that came by mail, read in a process of its own.

Whoever sent it may have built it to break its reader. That process gets no password
and no key, and is ended when it takes too long or too much. A scanned page has no text.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys

SECONDS, MEMORY = 10, 768 * 1024 * 1024
MOST_PAGES, MOST_TEXT = 50, 2_000_000


def text_of(content: bytes) -> str | None:
    """None when it could not be read."""
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-m", "cbrain.guards.pdf"],
            input=content,
            capture_output=True,
            timeout=SECONDS,
            # Some Pythons find their own library through this. Nothing else.
            env={n: os.environ[n] for n in ("LD_LIBRARY_PATH",) if n in os.environ},
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def main() -> int:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    except (ImportError, OSError, ValueError):
        pass  # not every system has these; the time above ends it all the same
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
    if reader.is_encrypted and not reader.decrypt(""):
        return 1
    left = MOST_TEXT
    for page in reader.pages[:MOST_PAGES]:
        text = page.extract_text()[:left]
        sys.stdout.buffer.write(text.encode("utf-8", "replace") + b"\n")
        left -= len(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
