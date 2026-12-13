"""Account-deletion lifecycle regressions (validation file 06, F05)."""

import pytest

from tests.integration.test_account_cache_url_refresh_errors import delete_account


@pytest.mark.asyncio
async def test_admin_cannot_delete_own_account(system):
    """F05-C7 (owner 2026-12-12): admin self-deletion is forbidden (403).

    The account must survive the attempt — removal of an admin has to go
    through another admin's lifecycle action (file 09). The integration
    fixture's teardown removes the disposable account afterwards.
    """
    admin = await system.account(admin=True)

    response = await delete_account(system, admin)

    assert response.status_code == 403
    assert response.json()["code"] == "ADMIN_DELETE_FORBIDDEN"

    profile = await system.http.request(
        "GET", "/api/v1/users/me", headers=admin["headers"]
    )
    assert profile.status_code == 200
