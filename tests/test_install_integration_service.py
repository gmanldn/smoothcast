"""Offline integration service authentication checks."""
from unittest.mock import patch

import pytest

from scripts.ci import install_integration_service as service


def test_active_account_api_access():
    with patch.object(service, "run", side_effect=["owner", "true"]) as run:
        service.check_github_access()
    assert run.call_count == 2
    assert run.call_args_list[0].args == (
        "gh", "api", "--hostname", "github.com", "user", "--jq", ".login"
    )
    assert run.call_args_list[1].args[-2:] == ("--jq", ".permissions.push")


@pytest.mark.parametrize("login", ["", "null"])
def test_no_authenticated_identity(login):
    with patch.object(service, "run", return_value=login) as run:
        with pytest.raises(RuntimeError, match="no authenticated identity"):
            service.check_github_access()
    assert run.call_count == 1


@pytest.mark.parametrize("permission", ["false", "null", ""])
def test_no_push_permission(permission):
    with patch.object(service, "run", side_effect=["owner", permission]):
        with pytest.raises(RuntimeError, match="lacks repository push"):
            service.check_github_access()


@pytest.mark.parametrize("replies, message", [
    ([RuntimeError("private detail")], "authentication unavailable"),
    (["owner", RuntimeError("private detail")], "repository access unavailable"),
])
def test_api_failure_is_redacted(replies, message):
    with patch.object(service, "run", side_effect=replies):
        with pytest.raises(RuntimeError, match=message) as error:
            service.check_github_access()
    assert "private detail" not in str(error.value)


def test_unit_is_noninteractive_and_backs_off():
    assert "RestartSec=60" in service.UNIT
    assert "GH_PROMPT_DISABLED=1" in service.UNIT
    assert "GIT_TERMINAL_PROMPT=0" in service.UNIT
