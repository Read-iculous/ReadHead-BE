"""F-FDBK — system feedback submission + admin triage (unit level)."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.schemas.feedback import (
    SystemFeedbackCreateRequest,
    SystemFeedbackStatusUpdateRequest,
)
from app.services import feedback_service


@pytest.mark.asyncio
class TestSystemFeedbackSchemas:
    def test_accepts_a_minimal_submission(self) -> None:
        data = SystemFeedbackCreateRequest(message="Chart Ngày về 0 lúc nửa đêm")
        assert data.category == "other"
        assert data.page_url is None

    def test_rejects_too_short_message(self) -> None:
        with pytest.raises(Exception):
            SystemFeedbackCreateRequest(message="abc")

    def test_rejects_unknown_category(self) -> None:
        with pytest.raises(Exception):
            SystemFeedbackCreateRequest(message="Valid message", category="spam")

    def test_status_update_literal(self) -> None:
        assert SystemFeedbackStatusUpdateRequest(status="resolved").status == "resolved"
        with pytest.raises(Exception):
            SystemFeedbackStatusUpdateRequest(status="deleted")


@pytest.mark.asyncio
async def test_submit_stores_category_message_and_page(monkeypatch) -> None:
    added = []

    class FakeDb:
        def add(self, row) -> None:
            added.append(row)

        async def flush(self) -> None:
            return None

    @asynccontextmanager
    async def fake_transaction():
        yield FakeDb()

    monkeypatch.setattr(feedback_service, "transaction", fake_transaction)
    principal = SimpleNamespace(user_id=uuid4())
    data = SystemFeedbackCreateRequest(
        category="bug",
        message="Dwell chip không hiện trên Wikipedia",
        page_url="https://en.wikipedia.org/wiki/Cat",
    )
    result = await feedback_service.submit_system_feedback(principal, data)
    row = added[0]
    assert result["data"]["message"] == data.message
    assert row.user_id == principal.user_id
    assert row.category == "bug"
    assert row.page_url.endswith("/wiki/Cat")


@pytest.mark.asyncio
async def test_admin_status_update_404_for_unknown_id(monkeypatch) -> None:
    class FakeResult:
        def scalar_one_or_none(self):
            return None

    class FakeDb:
        async def execute(self, _stmt):
            return FakeResult()

    @asynccontextmanager
    async def fake_transaction():
        yield FakeDb()

    monkeypatch.setattr(feedback_service, "transaction", fake_transaction)
    from app.core.exceptions import AppException

    with pytest.raises(AppException) as excinfo:
        await feedback_service.admin_update_system_feedback_status(
            SimpleNamespace(user_id=uuid4()), uuid4(), "read"
        )
    assert excinfo.value.status == 404
