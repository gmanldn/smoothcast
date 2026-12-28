"""Federation secrets never survive redaction (docs/FEDERATED_ROOMS.md)."""
from federation_policy import generate_pin
from federation_redact import MASK, redact


def test_a_generated_pin_is_masked_wherever_it_appears():
    pin = generate_pin()
    for text in (f"bad pin {pin} for room", f"smoothcast://join?x=1#pin={pin}", f"PIN: {pin}"):
        assert pin not in redact(text)
        assert MASK in redact(text)


def test_pin_parameter_keeps_its_key_and_longer_digit_runs_are_left_alone():
    assert redact("pin=12345678") == f"pin={MASK}"
    assert redact("id 123456789 and 1234567") == "id 123456789 and 1234567"


def test_private_key_blocks_are_removed_even_when_truncated():
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----"
    assert "AAAA" not in redact(f"loaded {key} ok")
    assert "AAAA" not in redact("-----BEGIN PRIVATE KEY-----\nAAAA")


def test_non_text_input_is_stringified_not_raised():
    assert redact(None) == "None"
    assert redact(12345678) == MASK
