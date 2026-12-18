"""`ticket_digest --next` ranks tickets with merged develop work last (#8111)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ticket_digest as td  # noqa: E402


def test_only_merged_pr_subjects_count_and_the_pr_number_is_ignored():
    assert td.landed_numbers([
        "fix: fence late copy (Refs #7977) (#7979)",
        "test: wip slice (Refs #7981)",
        "feat: primary only Refs #10 #11 (#12)",
    ]) == {7977, 10}


def test_landed_tickets_sort_last_but_stay_in_order():
    issues = [{"number": n} for n in (1, 2, 3, 4)]
    assert [i["number"] for i in td.deprioritise_landed(issues, {1, 3})] == [2, 4, 1, 3]


def test_no_landed_tickets_changes_nothing():
    issues = [{"number": n} for n in (5, 6)]
    assert td.deprioritise_landed(issues, set()) == issues


def test_ticket_then_pr_trailing_pair_names_the_ticket():
    assert td.landed_numbers(["fix(ui): Media, Automatically (#7619) (#7620)"]) == {7619}


def test_awaiting_verification_tickets_are_excluded_from_next():
    assert "awaiting-verification" in td.SKIP_LABELS
