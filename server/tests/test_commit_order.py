"""A write is committed before the client gets its answer (``ais.db.DbSession``)."""

from __future__ import annotations

import re

from sqlalchemy import event
from sqlalchemy.orm import Session

from ais.api import app
from tests.conftest import ROOT, AuthClient, current_rev


def test_commit_comes_before_the_response(editor, editor_token):
    order: list[str] = []

    async def recording(scope, receive, send):
        async def note(message):
            order.append(message["type"])
            await send(message)

        await app(scope, receive, note)

    def committed(_session):
        order.append("commit")

    rev = current_rev(editor)
    event.listen(Session, "after_commit", committed)
    try:
        assert AuthClient(recording, editor_token).put("/api/v1/tags/first", json={}, if_match=rev).status_code == 200
    finally:
        event.remove(Session, "after_commit", committed)
    assert "commit" in order[: order.index("http.response.start")]


def test_no_route_uses_the_session_without_its_scope():
    for path in (ROOT / "server" / "ais").glob("*.py"):
        if path.name != "db.py":
            assert not re.search(r"Depends\(\s*get_session", path.read_text()), f"{path.name}: use DbSession"
