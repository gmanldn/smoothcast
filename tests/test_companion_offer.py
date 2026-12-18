"""Install-time Companion question (#4241): explain, ask once, never touch a browser."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]
import companion_offer
import sender_companion_files


def _offer(root, answer, capsys, **kwargs):
    asked, prepared = [], []

    def ask(prompt):
        asked.append(prompt)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def prepare(where):
        prepared.append(where)
        return where / "data" / "smoothcast-companion"

    companion_offer.offer(root, ask=ask, prepare=kwargs.pop("prepare", prepare),
                          interactive=kwargs.pop("interactive", True), developer=kwargs.pop("developer", True))
    return asked, prepared, capsys.readouterr().err


def test_the_question_explains_why_what_and_privacy_before_asking(tmp_path, capsys):
    asked, prepared, text = _offer(tmp_path, "", capsys)
    assert asked == ["Set up the SmoothCast Companion now? [Y/n] "] and prepared == [tmp_path]
    for phrase in ("Why:", "only a picture", "Title unavailable", "What it does:", "title, length and position",
                   "Privacy:", "Never web addresses or history", "chrome://extensions", "Load unpacked",
                   str(tmp_path / "data" / "smoothcast-companion")):
        assert phrase in text, phrase
    assert (tmp_path / companion_offer.CHOICE).read_text().strip() == "accepted"
    assert _offer(tmp_path, "", capsys) == ([], [], "")  # once per install


def test_declining_is_remembered_and_prepares_nothing(tmp_path, capsys):
    asked, prepared, text = _offer(tmp_path, "No", capsys)
    assert asked and not prepared and "offers it again whenever you cast a tab" in text
    assert (tmp_path / companion_offer.CHOICE).read_text().strip() == "declined"
    assert _offer(tmp_path, "yes", capsys) == ([], [], "")


def test_unattended_checkout_unclear_or_failed_runs_record_no_answer(tmp_path, capsys):
    assert _offer(tmp_path, "yes", capsys, interactive=False) == ([], [], "")
    for answer in ("maybe", EOFError()):
        asked, prepared, _ = _offer(tmp_path, answer, capsys)
        assert asked and not prepared

    def broken(_root):
        raise OSError("disk full")

    _, _, text = _offer(tmp_path, "y", capsys, prepare=broken)
    assert "Companion not prepared (disk full)" in text
    assert not (tmp_path / companion_offer.CHOICE).exists()  # asked again next time
    (tmp_path / ".git").mkdir()
    assert _offer(tmp_path, "yes", capsys) == ([], [], "")


def test_unpack_writes_the_packaged_extension_into_the_user_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    folder = companion_offer.unpack(ROOT)
    assert folder.name == "smoothcast-companion" and tmp_path in folder.parents
    expected = sender_companion_files.files()
    assert {p.name for p in folder.iterdir()} == set(expected)
    for name in ("manifest.json", "collector.js", "worker.js", "popup.html", "popup.js"):
        assert (folder / name).read_bytes() == expected[name]
    assert (folder / "icon-128.png").read_bytes().startswith(b"\x89PNG")
    (folder / "worker.js").write_text("stale")
    sender_companion_files.write(folder)  # an update refreshes the loaded copy in place
    assert (folder / "worker.js").read_bytes() == sender_companion_files.files()["worker.js"]


def test_installer_and_web_page_share_one_answer_file(tmp_path):
    assert companion_offer.CHOICE == sender_companion_files.CHOICE
    assert sender_companion_files.offer_pending(tmp_path)
    (tmp_path / companion_offer.CHOICE).write_text("declined\n")
    assert not sender_companion_files.offer_pending(tmp_path)


def test_customer_offer_never_unpacks_or_recommends_developer_mode(tmp_path, capsys):
    def forbidden(_root):
        raise AssertionError("customer setup must not unpack an extension")

    asked, prepared, text = _offer(tmp_path, "yes", capsys, developer=False, prepare=forbidden)
    assert asked and not prepared
    assert "Chrome Web Store availability" in text and "identify media manually" in text
    assert "Developer mode" not in text and "Load unpacked" not in text
    assert (tmp_path / companion_offer.CHOICE).read_text().strip() == "accepted"
