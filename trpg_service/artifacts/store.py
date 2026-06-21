from dataclasses import dataclass
from pathlib import Path
from shutil import copy2

from trpg_service.artifacts.hashing import sha256_file


@dataclass(frozen=True)
class StoredArtifactFile:
    path: Path
    sha256: str
    size_bytes: int


class ArtifactStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def import_file(self, source: str | Path) -> StoredArtifactFile:
        source_path = Path(source)
        digest = sha256_file(source_path)
        target_dir = self.root / digest[:2] / digest[2:4] / digest
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / source_path.name
        if not target.exists():
            copy2(source_path, target)
        return StoredArtifactFile(
            path=target,
            sha256=digest,
            size_bytes=target.stat().st_size,
        )
