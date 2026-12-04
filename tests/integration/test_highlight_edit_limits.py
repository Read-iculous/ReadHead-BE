"""BE-26: highlight editing, 200-per-page limit and sync push edge cases."""

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.models.highlight import Highlight

HL_URL = "/api/v1/reading/highlights"
PAGE = "https://example.com/article"


async def seed_highlight(
    system: SimpleNamespace,
    account: dict,
    page_url: str = PAGE,
    note: str | None = "original note",
    color: str = "yellow",
    deleted: bool = False,
    version: int = 1,
) -> UUID:
    """Insert one highlight row directly."""
    async with system.db() as db:
        row = Highlight(
            id=uuid4(),
            user_id=UUID(account["id"]),
            page_url=page_url,
            highlighted_text="Important text passage",
            user_note=note,
            color=color,
            is_deleted=deleted,
            version=version,
        )
        db.add(row)
        await db.commit()
        return row.id


# ---------------------------------------------------------------------------
# PATCH /reading/highlights/{id}
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_patch_highlight_updates_note_color_and_syncs(system) -> None:
    """Only user_note/color change; version bumps and the update syncs."""
    account = await system.account()
    hid = await seed_highlight(system, account, version=2)
    edited = await system.http.patch(
        f"{HL_URL}/{hid}",
        headers=account["headers"],
        json={"user_note": "Updated note for the research paper", "color": "green"},
    )
    assert edited.status_code == 200
    data = edited.json()["data"]
    assert data["user_note"] == "Updated note for the research paper"
    assert data["color"] == "green"
    assert data["version"] == 3
    assert data["page_url"] == PAGE
    assert data["highlighted_text"] == "Important text passage"  # immutable
    # Other devices receive the update event.
    pull = await system.http.post("/api/v1/sync/pull", headers=account["headers"], json={})
    updates = pull.json()["data"]["updated_highlights"]
    assert updates and updates[0]["id"] == str(hid)
    assert updates[0]["color"] == "green"


@pytest.mark.asyncio
async def test_patch_highlight_unknown_foreign_tombstoned_are_404(system) -> None:
    """Unknown, foreign and tombstoned ids all return HIGHLIGHT_NOT_FOUND."""
    owner = await system.account()
    hid = await seed_highlight(system, owner)
    other = await system.account()
    foreign = await system.http.patch(
        f"{HL_URL}/{hid}",
        headers=other["headers"],
        json={"color": "green"},
    )
    assert foreign.status_code == 404
    assert foreign.json()["code"] == "HIGHLIGHT_NOT_FOUND"
    unknown = await system.http.patch(
        f"{HL_URL}/{uuid4()}",
        headers=owner["headers"],
        json={"color": "green"},
    )
    assert unknown.status_code == 404
    await system.http.delete(f"{HL_URL}/{hid}", headers=owner["headers"])
    tombstoned = await system.http.patch(
        f"{HL_URL}/{hid}",
        headers=owner["headers"],
        json={"color": "blue"},
    )
    assert tombstoned.status_code == 404


@pytest.mark.asyncio
async def test_patch_highlight_validation_errors(system) -> None:
    """Invalid color and empty payload return 422 VALIDATION_ERROR."""
    account = await system.account()
    hid = await seed_highlight(system, account)
    bad_color = await system.http.patch(
        f"{HL_URL}/{hid}",
        headers=account["headers"],
        json={"color": "magenta"},
    )
    assert bad_color.status_code == 422
    empty = await system.http.patch(
        f"{HL_URL}/{hid}", headers=account["headers"], json={}
    )
    assert empty.status_code == 422
    assert empty.json()["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# POST /reading/highlights — 200 per page limit, duplicates allowed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_201st_highlight_on_one_page_rejected(system) -> None:
    """The cap counts non-deleted highlights per page_url; 201st is 422."""
    account = await system.account()
    from app.core.config import get_settings

    settings = get_settings()
    # Seed 200 live highlights on one page directly (deterministic count).
    async with system.db() as db:
        for i in range(settings.highlight_max_per_page):
            db.add(
                Highlight(
                    id=uuid4(),
                    user_id=UUID(account["id"]),
                    page_url=PAGE,
                    highlighted_text=f"passage {i}",
                    color="yellow",
                )
            )
        await db.commit()
    response = await system.http.post(
        HL_URL,
        headers=account["headers"],
        json=dict(
            page_url=PAGE,
            highlighted_text="one passage too many",
            user_note=None,
        ),
    )
    assert response.status_code == 422
    error = response.json()
    assert error["code"] == "VALIDATION_ERROR"
    assert error["field"] == "page_url"
    assert str(settings.highlight_max_per_page) in error["detail"]
    # A different page is unaffected.
    other_page = await system.http.post(
        HL_URL,
        headers=account["headers"],
        json=dict(page_url="https://other.dev/x", highlighted_text="fine here"),
    )
    assert other_page.status_code == 201


@pytest.mark.asyncio
async def test_deleted_highlights_free_cap_and_duplicates_allowed(system) -> None:
    """Tombstones do not count; duplicate text on a page is allowed."""
    account = await system.account()
    hid = await seed_highlight(system, account)
    duplicate = await system.http.post(
        HL_URL,
        headers=account["headers"],
        json=dict(
            page_url=PAGE,
            highlighted_text="Important text passage",
            user_note="duplicate is fine",
        ),
    )
    assert duplicate.status_code == 201
    # Deleting one highlight frees its slot for the same page.
    deleted = await system.http.delete(f"{HL_URL}/{hid}", headers=account["headers"])
    assert deleted.status_code == 204
    refill = await system.http.post(
        HL_URL,
        headers=account["headers"],
        json=dict(page_url=PAGE, highlighted_text="slot reused"),
    )
    assert refill.status_code == 201


# ---------------------------------------------------------------------------
# Sync push edge cases (§8.2; already implemented, regression-covered here)
# ---------------------------------------------------------------------------


def mutation(
    action: str,
    entity_id,
    entity_type: str = "conversation",
    base_version: int | None = 1,
    payload: dict | None = None,
) -> dict:
    """One push mutation payload."""
    result = dict(
        entity_type=entity_type,
        action=action,
        entity_id=str(entity_id),
        payload=payload or {},
    )
    if base_version is not None:
        result["base_version"] = base_version
    return result


@pytest.mark.asyncio
async def test_push_stale_update_against_tombstone_conflicts(system) -> None:
    """A stale update vs a tombstoned row is 409 with server_record.is_deleted."""
    account = await system.account()
    async with system.db() as db:
        from app.models.conversation import Conversation

        conversation = Conversation(
            id=uuid4(),
            user_id=UUID(account["id"]),
            title="Live",
            is_deleted=True,
            version=5,
        )
        db.add(conversation)
        await db.commit()
        cid = conversation.id
    push = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json={"mutations": [mutation("update", cid, payload={"title": "Zombie"})]},
    )
    assert push.status_code == 409
    error = push.json()
    assert error["code"] == "SYNC_CONFLICT"
    assert error["server_record"]["is_deleted"] is True


@pytest.mark.asyncio
async def test_push_duplicate_create_conflicts_without_upsert(system) -> None:
    """A create for an existing entity_id is 409 — never an upsert."""
    account = await system.account()
    async with system.db() as db:
        from app.models.conversation import Conversation

        conversation = Conversation(
            id=uuid4(),
            user_id=UUID(account["id"]),
            title="Existing",
            version=1,
        )
        db.add(conversation)
        await db.commit()
        cid = conversation.id
    push = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json={
            "mutations": [
                mutation(
                    "create",
                    cid,
                    base_version=None,
                    payload={"title": "Upsert Attempt", "page_url": None},
                )
            ]
        },
    )
    assert push.status_code == 409
    assert push.json()["code"] == "SYNC_CONFLICT"
    from sqlalchemy import select

    from app.models.conversation import Conversation as C

    async with system.db() as db:
        row = await db.scalar(select(C).where(C.id == cid))
        assert row.title == "Existing"  # untouched


@pytest.mark.asyncio
async def test_push_batch_with_one_conflict_applies_zero_mutations(system) -> None:
    """A single 409 rolls back the entire batch (all-or-nothing, ISSUE-036)."""
    account = await system.account()
    from sqlalchemy import select

    from app.models.conversation import Conversation

    good_id, conflict_id = uuid4(), uuid4()
    async with system.db() as db:
        db.add(
            Conversation(
                id=conflict_id,
                user_id=UUID(account["id"]),
                title="Existing",
                version=1,
            )
        )
        await db.commit()
    push = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json={
            "mutations": [
                mutation(
                    "create",
                    good_id,
                    base_version=None,
                    payload={"title": "Should Roll Back", "page_url": None},
                ),
                mutation(
                    "create",
                    conflict_id,
                    base_version=None,
                    payload={"title": "Conflicting", "page_url": None},
                ),
            ]
        },
    )
    assert push.status_code == 409
    async with system.db() as db:
        row = await db.scalar(select(Conversation).where(Conversation.id == good_id))
        assert row is None  # the valid mutation was rolled back too
