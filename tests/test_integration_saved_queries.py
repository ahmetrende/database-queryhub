"""Saved queries against a real control DB (migration 244 + favorites.py).

Run with QH_RUN_INTEGRATION=1 and BOT_DB_* pointing at a throwaway database
with every migration applied. The test writes and deletes its own rows only
(owner U0ITSAVE01).
"""
import os

import pytest

from queryhub import db, favorites

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

WHO = "U0ITSAVE01"


@pytest.fixture(autouse=True)
def _clean():
    db.execute("DELETE FROM query_favorites WHERE slack_user_id = %s", (WHO,))
    yield
    db.execute("DELETE FROM query_favorites WHERE slack_user_id = %s", (WHO,))


def _add(sql, **kw):
    return favorites.add(principal_id=WHO, query=sql, target_server_id=None,
                         database_name=kw.pop("db", None), **kw)


def test_the_schema_is_stored_and_a_repeat_save_updates_it():
    first = _add("select 1", default_schema="sales")
    assert first["default_schema"] == "sales"
    again = _add("select 1", default_schema="billing")
    assert (again["id"], again["default_schema"]) == (first["id"], "billing")
    assert favorites.count_for(WHO) == 1


def test_the_limit_refuses_a_new_query_and_keeps_every_old_one(monkeypatch):
    monkeypatch.setattr(favorites, "MAX_PER_USER", 2)
    _add("select 1")
    _add("select 2", db="orders")
    with pytest.raises(favorites.FavoritesFull):
        _add("select 3")
    with pytest.raises(favorites.FavoritesFull):
        _add("select 2")                # another database is another query
    _add("select 2", db="orders")       # saved already
    assert favorites.count_for(WHO) == 2
