"""BE-26: bulk conversation delete, rename and streaming-lease guards."""

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.conversation import Conversation, Message

CID_LIST_URL = "/api/v1/conversations"


async def seed_conversations(
    system: SimpleNamespace, account: dict, count: int, live: bool = True
) -> list[UUID]:
    """Insert N conversations directly with deterministic ids."""
    ids = []
    async with system.db() as db:
        for i in range(count):
            conversation = Conversation(
                id=uuid4(),
                user_id=UUID(account["id"]),
                title=f"Conversation {i}",
                page_url=f"https://example.com/{i}",
                page_title=f"P{i}",
                is_deleted=not live,
            )
            db.add(conversation)
            await db.flush()
            db.add(
                Message(
                    id=uuid4(),
                    conversation_id=conversation.id,
                    sender_role="user",
                    content=f"turn {i}",
                )
            )
            ids.append(conversation.id)
        await db.commit()
    return ids


async def conversation_row(system: SimpleNamespace, cid: UUID) -> dict:
    """Read one conversation row back through the ORM."""
    async with system.db() as db:
        row = await db.scalar(select(Conversation).where(Conversation.id == cid))
        return dict(
            is_deleted=row.is_deleted,
            version=row.version,
            title=row.title,
            page_url=row.page_url,
        )


@pytest.mark.asyncio
async def test_bulk_delete_tombstones_all_and_is_idempotent(system) -> None:
    """Every live conversation is tombstoned; re-running counts nothing."""
    account = await system.account()
    ids = await seed_conversations(system, account, 3)
    first = await system.http.delete(CID_LIST_URL, headers=account["headers"])
    assert first.status_code == 200
    assert first.json()["data"] == {"deleted_count": 3, "skipped_streaming": 0}
    for cid in ids:
        row = await conversation_row(system, cid)
        assert row["is_deleted"] is True
        assert row["version"] == 2
    # Idempotent re-run: already-tombstoned rows are not counted again.
    again = await system.http.delete(CID_LIST_URL, headers=account["headers"])
    assert again.json()["data"] == {"deleted_count": 0, "skipped_streaming": 0}
    # Single delete on the tombstoned row is 404, never a second tombstone.
    response = await system.http.delete(
        f"{CID_LIST_URL}/{ids[0]}", headers=account["headers"]
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_bulk_delete_tombstones_flow_through_sync_pull(system) -> None:
    """One delete tombstone per deleted conversation appears in sync/pull."""
    account = await system.account()
    ids = await seed_conversations(system, account, 2)
    deleted = await system.http.delete(CID_LIST_URL, headers=account["headers"])
    assert deleted.status_code == 200
    pull = await system.http.post("/api/v1/sync/pull", headers=account["headers"], json={})
    assert pull.status_code == 200
    pulled = pull.json()["data"]["updated_conversations"]
    assert len(pulled) == 2
    assert {item["id"] for item in pulled} == {str(cid) for cid in ids}
    assert all(item["is_deleted"] is True for item in pulled)
    assert all(item["version"] == 2 for item in pulled)


@pytest.mark.asyncio
async def test_bulk_delete_skips_streaming_conversation(system) -> None:
    """A conversation with an active stream lease is skipped, not failed."""
    account = await system.account()
    ids = await seed_conversations(system, account, 3)
    streaming_id, spared_id = ids[0], ids[1]
    # Simulate the active stream lease exactly as StreamLease.acquire writes it.
    lease_key = f"conversation_stream:{account['id']}:{streaming_id}"
    await system.cache.set(lease_key, "lease-owner", ex=30)
    try:
        response = await system.http.delete(CID_LIST_URL, headers=account["headers"])
        assert response.status_code == 200
        data = response.json()["data"]
        assert data == {"deleted_count": 2, "skipped_streaming": 1}
        spared = await conversation_row(system, streaming_id)
        assert spared["is_deleted"] is False
        assert spared["version"] == 1  # untouched
        deleted = await conversation_row(system, spared_id)
        assert deleted["is_deleted"] is True
        # Once the stream ends (key gone), re-running deletes the spared row.
        await system.cache.delete(lease_key)
        rerun = await system.http.delete(CID_LIST_URL, headers=account["headers"])
        assert rerun.json()["data"] == {"deleted_count": 1, "skipped_streaming": 0}
    finally:
        await system.cache.delete(lease_key)


@pytest.mark.asyncio
async def test_bulk_delete_does_not_touch_reading_history(system) -> None:
    """The bulk delete is scoped to conversations only (§7.3a)."""
    account = await system.account()
    from datetime import datetime, timezone

    from app.models.reading_history import ReadingHistory

    await seed_conversations(system, account, 1)
    async with system.db() as db:
        db.add(
            ReadingHistory(
                id=uuid4(),
                user_id=UUID(account["id"]),
                page_url="https://example.com/keep",
                page_title="Keep",
                reading_time_seconds=30,
                visited_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()
    await system.http.delete(CID_LIST_URL, headers=account["headers"])
    listed = await system.http.get("/api/v1/reading/history", headers=account["headers"])
    assert listed.json()["data"]["total"] == 1


@pytest.mark.asyncio
async def test_single_delete_streaming_returns_busy_without_tombstone(system) -> None:
    """DELETE /conversations/{id} against a streaming conversation is 409."""
    account = await system.account()
    (cid,) = await seed_conversations(system, account, 1)
    lease_key = f"conversation_stream:{account['id']}:{cid}"
    await system.cache.set(lease_key, "lease-owner", ex=30)
    try:
        response = await system.http.delete(
            f"{CID_LIST_URL}/{cid}", headers=account["headers"]
        )
        assert response.status_code == 409
        assert response.json()["code"] == "CONVERSATION_BUSY"
        row = await conversation_row(system, cid)
        assert row["is_deleted"] is False  # no tombstone written
        # After the stream ends the same delete succeeds.
        await system.cache.delete(lease_key)
        retry = await system.http.delete(
            f"{CID_LIST_URL}/{cid}", headers=account["headers"]
        )
        assert retry.status_code == 204
    finally:
        await system.cache.delete(lease_key)


@pytest.mark.asyncio
async def test_rename_updates_title_version_and_sync(system) -> None:
    """PATCH /conversations/{id} persists the title and emits an update event."""
    account = await system.account()
    (cid,) = await seed_conversations(system, account, 1)
    pull_before = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json={}
    )
    before = pull_before.json()["data"]["updated_conversations"]
    assert before[0]["title"] == "Conversation 0"
    renamed = await system.http.patch(
        f"{CID_LIST_URL}/{cid}",
        headers=account["headers"],
        json={"title": "Renamed Conversation Title"},
    )
    assert renamed.status_code == 200
    data = renamed.json()["data"]
    assert data["title"] == "Renamed Conversation Title"
    assert data["version"] == 2
    assert data["is_deleted"] is False
    row = await conversation_row(system, cid)
    assert row["title"] == "Renamed Conversation Title"
    # The update flows to other devices via pull.
    pull_after = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json={}
    )
    updates = pull_after.json()["data"]["updated_conversations"]
    newest = [item for item in updates if item["id"] == str(cid)]
    assert newest and newest[0]["title"] == "Renamed Conversation Title"
    assert newest[0]["version"] == 2


@pytest.mark.asyncio
async def test_rename_tombstoned_returns_not_found(system) -> None:
    """Titles of tombstones are never modified (§7.3b)."""
    account = await system.account()
    (cid,) = await seed_conversations(system, account, 1, live=False)
    response = await system.http.patch(
        f"{CID_LIST_URL}/{cid}",
        headers=account["headers"],
        json={"title": "Should Fail"},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "CONVERSATION_NOT_FOUND"
    row = await conversation_row(system, cid)
    assert row["title"] == "Conversation 0"


@pytest.mark.asyncio
async def test_rename_validation_bounds(system) -> None:
    """Missing/empty/oversized titles return 422 VALIDATION_ERROR."""
    account = await system.account()
    (cid,) = await seed_conversations(system, account, 1)
    oversized = await system.http.patch(
        f"{CID_LIST_URL}/{cid}",
        headers=account["headers"],
        json={"title": "x" * 256},
    )
    assert oversized.status_code == 422
    empty = await system.http.patch(
        f"{CID_LIST_URL}/{cid}", headers=account["headers"], json={"title": ""}
    )
    assert empty.status_code == 422
    missing = await system.http.patch(
        f"{CID_LIST_URL}/{cid}", headers=account["headers"], json={}
    )
    assert missing.status_code == 422


@pytest.mark.asyncio
async def test_conversations_list_shape_and_tombstone_filtering(system) -> None:
    """GET /conversations excludes tombstones and exposes version/is_deleted."""
    account = await system.account()
    ids = await seed_conversations(system, account, 2)
    await system.http.delete(
        f"{CID_LIST_URL}/{ids[0]}", headers=account["headers"]
    )
    listed = await system.http.get(CID_LIST_URL, headers=account["headers"])
    assert listed.status_code == 200
    items = listed.json()["data"]["items"]
    assert len(items) == 1
    item = items[0]
    assert item["id"] == str(ids[1])
    assert item["version"] == 1
    assert item["is_deleted"] is False


@pytest.mark.asyncio
async def test_delete_history_contract_unchanged_after_bulk_delete(system) -> None:
    """DELETE /reading/history keeps its anonymization contract (regression)."""
    account = await system.account()
    from datetime import datetime, timezone

    from app.models.reading_history import ReadingHistory

    await seed_conversations(system, account, 1)
    async with system.db() as db:
        db.add(
            ReadingHistory(
                id=uuid4(),
                user_id=UUID(account["id"]),
                page_url="https://example.com/a",
                page_title="A",
                reading_time_seconds=10,
                visited_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()
    await system.http.delete(CID_LIST_URL, headers=account["headers"])
    cleared = await system.http.delete(
        "/api/v1/reading/history", headers=account["headers"]
    )
    assert cleared.status_code == 204
    async with system.db() as db:
        conversation = await db.scalar(
            select(Conversation).where(Conversation.user_id == UUID(account["id"]))
        )
        # The anonymization contract clears conversation URLs even for
        # tombstoned rows — the bulk delete must not have changed that.
        assert conversation.page_url is None
        history_count = await db.scalar(
            select(ReadingHistory.id).where(
                ReadingHistory.user_id == UUID(account["id"])
            )
        )
        assert history_count is None
