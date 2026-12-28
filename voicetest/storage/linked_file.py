"""Shared file operations for linked resources (agents, tests)."""

import json
from pathlib import Path
from typing import Any


def compute_etag(resource_id: str, version: float | str) -> str:
    """Compute a quoted ETag string from resource ID and version (mtime or timestamp)."""
    return f'"{resource_id}-{version}"'


_SKIPPED_DIRECTORIES = {"__pycache__", "node_modules", "site-packages", "venv", "env"}


def _skipped(relative: Path) -> bool:
    return any(part in _SKIPPED_DIRECTORIES or part.startswith(".") for part in relative.parts[:-1])


def python_modules(directory: Path) -> dict[str, Path]:
    """The Python modules of a linked agent directory, by relative path."""
    return {
        path.relative_to(directory).as_posix(): path
        for path in sorted(directory.rglob("*.py"))
        if path.is_file() and not _skipped(path.relative_to(directory))
    }


def read_source(path: Path) -> bytes:
    """A linked agent's source: the file's bytes, or every module of a directory."""
    if not path.is_dir():
        return path.read_bytes()
    parts: list[bytes] = []
    for relative, module in python_modules(path).items():
        parts.extend([relative.encode(), b"\0", module.read_bytes(), b"\0"])
    return b"".join(parts)


def source_version(path: Path) -> float:
    """Changes whenever a linked file, or any module in a linked directory, changes."""
    if not path.is_dir():
        return path.stat().st_mtime
    modules = python_modules(path)
    latest = max((module.stat().st_mtime for module in modules.values()), default=0.0)
    return latest + len(modules) / 1000


def check_file(path: str, resource_id: str) -> tuple[float, str]:
    """Check that a linked file or directory exists and return its (version, etag)."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")

    mtime = source_version(p)
    etag = compute_etag(resource_id, mtime)
    return mtime, etag


def read_json(path: str) -> list[Any] | dict[str, Any]:
    """Read and parse a JSON file."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")

    return json.loads(p.read_text())


def write_json(path: str, data: list[Any] | dict[str, Any]) -> None:
    """Write data to a JSON file with pretty formatting."""
    p = Path(path)
    p.write_text(json.dumps(data, indent=2) + "\n")
