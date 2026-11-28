import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs" / "windows-ffmpeg-provenance.md").read_text(encoding="utf-8")
LOCK = ROOT / "packaging" / "windows-ffmpeg.lock.json"


def test_provenance_lists_every_required_field():
    for field in ("Distributor", "Immutable FFmpeg version", "SHA-256", "Full configure flags",
                  "Declared DLLs", "Source distribution", "Security-update"):
        assert field in DOC, field


def test_undecided_doc_does_not_invent_a_hash_or_build():
    if not LOCK.exists():
        assert "BLOCKED" in DOC
        assert not re.search(r"\b[0-9a-f]{64}\b", DOC)
