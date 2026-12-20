import update_release_notes as N

SAMPLE = """# x
- ⬜ **18:56:23 · Maintenance** — chore(version): bump \\[sc-auto-patch\\] · [`1f50a21ab4d9`](https://x/y)
- 🟥 **18:56:23 · Fix** — fix: cast volume slider controls stream volume (Refs #588) · [`9489600bfd8e`](https://x/z)
- 🟪 **18:50:00 · Tests/CI** — test: something (Refs #1)
- 🟩 **18:40:00 · Feature** — feat(obs): record app.startup latency <!-- sc-changelog-pending -->
- 🟩 **18:30:00 · Feature** — feat(obs): record app.startup latency
"""


def test_parse_hides_bookkeeping_strips_links_and_dedupes():
    assert N.parse(SAMPLE) == ["fix: cast volume slider controls stream volume",
                               "feat(obs): record app.startup latency"]


def test_limit_and_missing_file(tmp_path):
    assert N.parse(SAMPLE, limit=1) == ["fix: cast volume slider controls stream volume"]
    assert N.load(tmp_path) == []
    (tmp_path / "CHANGELOG.md").write_text(SAMPLE, encoding="utf-8")
    assert len(N.load(tmp_path)) == 2


def test_read_is_bounded(tmp_path):
    (tmp_path / "CHANGELOG.md").write_text("x" * (N.MAX_BYTES * 2))
    assert N.load(tmp_path) == []
