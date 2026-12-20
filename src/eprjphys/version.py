"""Resolve the version from this checkout or its installed wheel, without importing the engine."""

from importlib import metadata
from pathlib import Path
from tomllib import load


def package_version() -> str:
    package = Path(__file__).resolve().parent
    project = package.parent.parent / "pyproject.toml"
    if package.parent.name == "src" and project.is_file():
        with project.open("rb") as stream:
            info = load(stream).get("project", {})
        if info.get("name") == "eprjphys":
            return str(info["version"])
    try:
        return metadata.version("eprjphys")
    except metadata.PackageNotFoundError:
        # Uninstalled source snapshots may lack both the manifest and wheel metadata.
        return "0+unknown"


__version__ = package_version()
