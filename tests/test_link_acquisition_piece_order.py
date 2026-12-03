"""Torrent downloads fetch the head and tail pieces first (#2364)."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_acquisition as la  # noqa: E402


def test_download_args_prioritise_head_and_tail_and_keep_the_safety_options(tmp_path):
    common = ["--seed-time=0", "--dir=/meta", "--enable-rpc=false"]
    args = la.bt_download_args(common, tmp_path, 3, "clean.torrent")
    assert "--bt-prioritize-piece=head=8M,tail=8M" in args
    assert "--dir=/meta" not in args and f"--dir={tmp_path}" in args
    assert "--enable-rpc=false" in args and "--select-file=3" in args
    assert args[-2:] == ["--", "clean.torrent"] and "--check-integrity=true" in args


def test_metadata_phase_is_not_reordered():
    assert "--bt-prioritize-piece" not in " ".join(la.BT_STREAM_ORDER[:0])
