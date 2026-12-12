"""Update settings parsing never selects an unknown channel or weakens verification (#579)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from settings import UpdateSettings  # noqa: E402


def test_default_channel_is_develop_and_known_channels_are_kept():
    assert UpdateSettings.from_config({}).channel == "develop"
    assert UpdateSettings.from_config({"update_channel": "develop"}).channel == "develop"
    assert UpdateSettings.from_config({"update_channel": "main"}).channel == "main"


@pytest.mark.parametrize("bad", [None, "", "Main", "master", "main ", ["main"], {"main": 1}, 1, True])
def test_unknown_channel_values_fall_back_to_develop(bad):
    assert UpdateSettings.from_config({"update_channel": bad}).channel == "develop"


@pytest.mark.parametrize("value", [None, 0, "", "false", "no", 1, "true", [], True])
def test_only_a_real_false_turns_release_verification_off(value):
    assert UpdateSettings.from_config({"release_check_verify": value}).verify_release is True
    assert UpdateSettings.from_config({}).verify_release is True
    assert UpdateSettings.from_config({"release_check_verify": False}).verify_release is False


@pytest.mark.parametrize("value", [None, 1, "true", "yes", [True]])
def test_release_checks_are_opt_in_with_a_real_true_only(value):
    assert UpdateSettings.from_config({"check_release_updates": value}).check_releases is False
    assert UpdateSettings.from_config({"auto_update": True}).check_releases is False
    assert UpdateSettings.from_config({"check_release_updates": True}).check_releases is True
