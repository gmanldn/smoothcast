import pathlib

README = pathlib.Path(__file__).resolve().parents[1] / "packaging" / "windows" / "README.md"


def test_readme_documents_the_msi_lifecycle_contract():
    text = " ".join(README.read_text(encoding="utf-8").split())
    for needed in ("msiexec /fa", "3010", "UNVERIFIED", "winsetup.bat", "per-user only",
                   "outside the install folder", "never force-stops"):
        assert needed in text, needed
