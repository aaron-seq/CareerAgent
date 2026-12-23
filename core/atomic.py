"""
Publish a local file completely or not at all.

Artifacts, the saved workspace, OAuth tokens and downloaded datasets all need
the same rule: a failed write must leave the previous file intact and no
partial copy behind.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO

logger = logging.getLogger(__name__)


@contextmanager
def atomic_write(path: Path, prefix: str | None = None) -> Iterator[IO[bytes]]:
    """Yield a private (0600) sibling file that replaces ``path`` on success.

    If the block, the flush or the replacement fails, ``path`` keeps its
    previous content, only this call's temporary file is removed and the
    original error propagates. The temporary file holds exactly what the caller
    writes, so private content must be encrypted before it reaches the handle.
    """
    file = tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=prefix or f".{path.stem}-", suffix=".part", delete=False
    )
    temporary = Path(file.name)
    try:
        yield file
        file.flush()
        os.fsync(file.fileno())
        file.close()
        os.replace(temporary, path)
    except BaseException:
        # Close first: Windows refuses to delete an open file. Neither clean-up
        # step may replace the error that explains the failed write.
        with suppress(OSError):
            file.close()
        try:
            temporary.unlink(missing_ok=True)
        except OSError as error:
            logger.warning(
                "Could not remove a temporary file in %s after a failed write (%s)",
                path.parent,
                type(error).__name__,
            )
        raise
