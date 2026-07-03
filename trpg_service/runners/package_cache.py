from __future__ import annotations

from pathlib import Path

from trpg_service.artifact_packages.reader import ArtifactPackageReader


class PackageReaderCache:
    """Per-turn ArtifactPackageReader cache."""

    def __init__(self) -> None:
        self._readers: dict[str, ArtifactPackageReader] = {}

    def reader(self, path: str | Path) -> ArtifactPackageReader:
        key = str(Path(path))
        if key not in self._readers:
            self._readers[key] = ArtifactPackageReader(path)
        return self._readers[key]
