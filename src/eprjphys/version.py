"""Resolve the version from this checkout or its installed wheel, without importing the engine."""

from pathlib import Path
from tomllib import load


def package_version() -> str:
    if __package__:
        try:
            from .server._distribution import VERSION
        except ModuleNotFoundError as exc:
            if exc.name != f"{__package__}.server._distribution":
                raise
        else:
            return VERSION
    package = Path(__file__).resolve().parent
    project = package.parent.parent / "pyproject.toml"
    if package.parent.name == "src" and project.is_file():
        with project.open("rb") as stream:
            info = load(stream).get("project", {})
        if info.get("name") == "eprjphys":
            ver = str(info.get("version") or "").strip()
            if ver:
                return ver
    from importlib import metadata

    try:
        dist_ver = metadata.version("eprjphys").strip()
        if dist_ver:
            return dist_ver
    except metadata.PackageNotFoundError:
        pass
    # Uninstalled source snapshots may lack both the manifest and wheel metadata.
    return "0+unknown"


__version__ = package_version()
