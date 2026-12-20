"""Resolve MCP destinations without exposing host paths in user-facing errors."""

import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def require_new_output(path: Path | None) -> None:
    if path is not None and path.exists():
        raise ValueError(f"Output {path.name!r} already exists. Choose a new filename.")


@contextmanager
def staged_output(path: Path) -> Iterator[Path]:
    """Give an overwriting renderer a private path, then exclusively create its export."""
    require_new_output(path)
    with tempfile.TemporaryDirectory(prefix="eprjphys_export_") as temp:
        staged = Path(temp) / path.name
        yield staged
        if staged.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            with staged.open("rb") as source, path.open("xb") as target:
                shutil.copyfileobj(source, target)


def check_output_root(resolved: Path, allowed_roots: tuple[Path, ...] | None) -> Path:
    if allowed_roots is not None:
        roots = tuple(root.resolve() for root in allowed_roots)
        hint = "Choose a destination under a directory allowed by the calling application."
    elif env_root := os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT"):
        roots = (Path(env_root).resolve(),)
        hint = "Choose a destination under EPRJPHYS_MCP_OUTPUT_ROOT on the MCP server."
    else:
        roots = (Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve())
        hint = (
            "Choose a destination under the server working directory or temporary directory, "
            "or set EPRJPHYS_MCP_OUTPUT_ROOT before starting the server."
        )
    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError(f"MCP destination is outside allowed output roots. {hint}")
    return resolved
