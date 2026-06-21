from trpg_service.artifacts.hashing import sha256_file
from trpg_service.artifacts.store import ArtifactStore


def test_sha256_file_is_content_based(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("same", encoding="utf-8")
    b.write_text("same", encoding="utf-8")

    assert sha256_file(a) == sha256_file(b)


def test_store_imports_file_by_hash(tmp_path):
    source = tmp_path / "demo.run.json"
    source.write_text('{"ok": true}', encoding="utf-8")
    store = ArtifactStore(tmp_path / "store")

    stored = store.import_file(source)

    assert stored.path.exists()
    assert stored.sha256 == sha256_file(source)
    assert stored.path.name == "demo.run.json"
    assert stored.path.read_text(encoding="utf-8") == '{"ok": true}'
    assert not str(stored.path).startswith(str(source.parent / "source"))
