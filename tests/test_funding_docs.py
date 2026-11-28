import pathlib
import re

DOC = pathlib.Path(__file__).resolve().parents[1] / "docs" / "FUNDING.md"
SECRET = re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}|whsec_[A-Za-z0-9]{8,}|acct_[A-Za-z0-9]{8,}")


def test_funding_doc_has_no_secrets_or_account_ids():
    assert not SECRET.search(DOC.read_text(encoding="utf-8"))


def test_funding_doc_states_policy_and_stays_honest():
    text = DOC.read_text(encoding="utf-8")
    assert "GPL-3.0-or-later" in text
    assert "not tax deductible" in text
    assert "no features" in text
    assert "SMOOTHCAST_DONATE_URL" in text


def test_repository_contains_no_stripe_secrets():
    root = DOC.parents[1]
    for path in list((root / "src").rglob("*.py")) + list((root / "docs").glob("*.md")):
        assert not SECRET.search(path.read_text(encoding="utf-8")), path


def test_readme_funding_section_matches_policy_and_links_the_doc():
    readme = (DOC.parents[1] / "README.md").read_text(encoding="utf-8")
    assert "docs/FUNDING.md" in readme and "no paywall" in readme
    assert "not tax deductible" in readme and "GPL-3.0-or-later" in readme
    assert not SECRET.search(readme)
