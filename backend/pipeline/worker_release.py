"""Release-drift detection and active-release handoff helpers for long-lived pipeline workers."""
from __future__ import annotations

import sys
from pathlib import Path


def active_release_handoff_target(
    repo_root: Path,
    *,
    active_release_file: Path | None = None,
) -> Path | None:
    """Return the active production release directory when it differs from `repo_root`.

    In production deploys, releases live at `<deploy_root>/releases/<sha>` and
    `<deploy_root>/active-release` stores the path of the currently live release.
    In local development checkouts or worktrees (not under a `releases/` directory),
    returns `None` unless `active_release_file` is explicitly provided.
    """
    resolved_root = Path(repo_root).resolve()
    pointer = active_release_file
    if pointer is None:
        if resolved_root.parent.name != "releases":
            return None
        pointer = resolved_root.parent.parent / "active-release"
    if not pointer.is_file():
        return None
    try:
        raw = pointer.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    target = Path(raw).resolve()
    if not target.is_dir() or target == resolved_root:
        return None
    return target


def worker_python_and_cwd(
    repo_root: Path,
    *,
    active_release_file: Path | None = None,
) -> tuple[str, Path]:
    """Return `(python_executable, cwd)` preferring the live active release if newer."""
    resolved_root = Path(repo_root).resolve()
    target = active_release_handoff_target(resolved_root, active_release_file=active_release_file)
    if target is not None:
        candidate = target / "backend" / ".venv" / "bin" / "python"
        if candidate.is_file():
            return str(candidate), target
    return sys.executable, resolved_root
