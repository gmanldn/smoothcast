"""Episode numbers are read whole: a long-running show's S01E1000 is episode 1000 (#709)."""
import series_model


def test_four_digit_episode_is_not_truncated_into_the_title():
    for name in ("Show.S01E1000.mkv", "Show S01E1000 - Title.mkv", "Show Season 1 Episode 1000.mkv"):
        parsed = series_model.parse(name)
        assert parsed is not None, name
        assert parsed["episode"] == 1000, name
        assert not parsed["title"].startswith("0"), name


def test_four_digit_range_end_is_read_whole():
    parsed = series_model.parse("Show.S01E1000-E1002.mkv")
    assert (parsed["episode"], parsed["episode_end"]) == (1000, 1002)


def test_an_unreadably_long_episode_is_not_guessed():
    assert series_model.parse("Show.S01E10000.mkv") is None


def test_three_digit_episodes_are_unchanged():
    parsed = series_model.parse("Show.S01E123.mkv")
    assert (parsed["episode"], parsed["title"]) == (123, "")
