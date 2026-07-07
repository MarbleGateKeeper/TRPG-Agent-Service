from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANUAL = ROOT / "docs" / "user-napcat-qq-manual-actions.zh-CN.md"
SMOKE = ROOT / "docs" / "napcat-qq-smoke.md"


def test_qq_handoff_manual_documents_archive_acceptance_cases():
    text = MANUAL.read_text(encoding="utf-8")

    for expected in (
        "@bot 办事对话",
        "群文件入包",
        "公开版",
        "私发完整版",
        "换团确认",
        "upload_private_file",
        "公开变体文件名与内容抽查",
    ):
        assert expected in text


def test_napcat_smoke_documents_handoff_archive_smoke_cases():
    text = SMOKE.read_text(encoding="utf-8")

    for expected in (
        "@bot table business",
        "import_group_file_as_artifact",
        "public variant",
        "private full package",
        "replaceActive",
        "upload_private_file",
        "public variant filename and content spot-check",
    ):
        assert expected in text
