"""Free-space guard for the steps that write large amounts of data (Phase 3, task 3.9).

Owner decision O5: D: has about 53 GB free and every heavy step stops below 15 GB. The steps call
require_free before they start: synth, project, snapshot and reset-learner (spec §0 rule 6). The
shell scripts apply the same threshold with `df -BG`. Sizes are whole GiB (2**30 bytes).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Final

GIB: Final[int] = 1024**3


class DiskError(RuntimeError):
    """The disk that holds the path has less free space than the step needs."""


def require_free(path: Path, min_gb: int = 15) -> int:
    """Return the whole GiB free on the disk holding `path`, or raise DiskError below `min_gb`."""
    free_gb = shutil.disk_usage(path).free // GIB
    if free_gb < min_gb:
        drive = path.resolve().anchor.rstrip("\\/") or "/"
        raise DiskError(f"{drive} free space below {min_gb} GB")
    return free_gb
