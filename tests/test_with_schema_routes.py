"""POST /explain/with-schema and PUT /sessions/with-schema.

The IdP client calls these two routes when a tab has a default schema. A
separate route tells the client that the server uses the schema: an older
server answers 404 there instead of a result without the schema.
"""
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from queryhub import teams
from queryhub.web import mapping, routes_data, routes_queries

CLAIMS = {"sub": "U0EXAMPLE001"}


class _Stop(Exception):
    pass


@pytest.fixture
def explain_calls(monkeypatch):
    """Run the explain route up to pre_flight.explain and record its kwargs."""
    calls = []
    target = SimpleNamespace(id=7, engine="postgres", enabled=True,
                             default_database="shop")
    monkeypatch.setattr(routes_queries.deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(routes_queries, "_target_by_alias", lambda alias: target)
    monkeypatch.setattr(teams, "effective_grant_for_user",
                        lambda uid, tid: {"allowed_databases": None})
    monkeypatch.setattr(routes_queries.admins, "is_super_admin", lambda uid: False)
    monkeypatch.setattr(routes_queries.admins, "is_admin", lambda uid: False)

    def fake_explain(*args, **kwargs):
        calls.append(kwargs)
        raise _Stop

    monkeypatch.setattr(routes_queries.pre_flight, "explain", fake_explain)
    return SimpleNamespace(calls=calls, target=target)


def _body(**extra):
    return routes_queries.ExplainIn(connectionId="shop-db", sql="SELECT 1", **extra)


def test_the_schema_route_passes_the_schema_to_explain(explain_calls):
    with pytest.raises(_Stop):
        routes_queries.explain_query_with_schema(_body(defaultSchema=" app "), CLAIMS)
    assert explain_calls.calls[0]["default_schema"] == "app"


def test_the_plain_route_still_ignores_the_schema(explain_calls):
    with pytest.raises(_Stop):
        routes_queries.explain_query(_body(defaultSchema="app"), CLAIMS)
    assert explain_calls.calls[0]["default_schema"] is None


@pytest.mark.parametrize("schema", [None, "", "   "])
def test_the_schema_route_needs_a_schema(explain_calls, schema):
    with pytest.raises(HTTPException) as exc:
        routes_queries.explain_query_with_schema(_body(defaultSchema=schema), CLAIMS)
    assert exc.value.status_code == 422
    assert explain_calls.calls == []


def test_the_schema_route_refuses_a_bad_name(explain_calls):
    with pytest.raises(HTTPException) as exc:
        routes_queries.explain_query_with_schema(_body(defaultSchema="a.b"), CLAIMS)
    assert exc.value.status_code == 422
    assert explain_calls.calls == []


def test_the_schema_route_refuses_a_non_postgres_target(explain_calls):
    explain_calls.target.engine = "mssql"
    with pytest.raises(HTTPException) as exc:
        routes_queries.explain_query_with_schema(_body(defaultSchema="dbo"), CLAIMS)
    assert exc.value.status_code == 422
    assert "PostgreSQL" in str(exc.value.detail)


# ---- sessions --------------------------------------------------------------

def _stored(monkeypatch, tabs, *, with_schema):
    seen = []
    monkeypatch.setattr(routes_data.deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(routes_data.db, "fetch_one", lambda sql, p: seen.append(p) or None)
    monkeypatch.setattr(routes_data.mapping, "session_entry", lambda r: r)
    route = (routes_data.sessions_upsert_with_schema if with_schema
             else routes_data.sessions_upsert)
    route(routes_data.SessionIn(name="w", tabs=tabs), CLAIMS)
    return json.loads(seen[0][2])


def test_the_schema_route_keeps_each_tab_schema(monkeypatch):
    stored = _stored(monkeypatch, [
        {"name": "a", "sql": "SELECT 1", "conn": "c1", "db": "shop", "defaultSchema": " app "},
        {"name": "b", "sql": "SELECT 2", "conn": "c1", "db": "shop"},
        {"name": "c", "sql": "SELECT 3", "conn": "c1", "db": "shop", "defaultSchema": ""},
    ], with_schema=True)
    assert stored[0]["defaultSchema"] == "app"
    assert "defaultSchema" not in stored[1]
    assert "defaultSchema" not in stored[2]


def test_the_plain_route_still_drops_the_schema(monkeypatch):
    stored = _stored(monkeypatch, [
        {"name": "a", "sql": "SELECT 1", "conn": "c1", "db": "shop", "defaultSchema": "app"},
    ], with_schema=False)
    assert "defaultSchema" not in stored[0]


@pytest.mark.parametrize("bad", ["a.b", "x" * 64, "drop table"])
def test_the_schema_route_refuses_a_bad_schema(monkeypatch, bad):
    with pytest.raises(HTTPException) as exc:
        _stored(monkeypatch, [{"name": "a", "defaultSchema": bad}], with_schema=True)
    assert exc.value.status_code == 422


def test_a_loaded_tab_carries_its_schema_only_when_stored():
    row = {"id": 4, "name": "w", "updated_at": None, "tabs": [
        {"name": "a", "sql": "SELECT 1", "connectionId": "c1", "databaseId": "shop",
         "defaultSchema": "app"},
        {"name": "b", "sql": "SELECT 2", "connectionId": "c1", "databaseId": "shop"},
    ]}
    tabs = mapping.session_entry(row)["tabs"]
    assert tabs[0]["defaultSchema"] == "app"
    assert "defaultSchema" not in tabs[1]


def test_both_routes_are_registered():
    paths = {(r.path, m) for r in routes_queries.router.routes
             for m in getattr(r, "methods", set())}
    paths |= {(r.path, m) for r in routes_data.router.routes
              for m in getattr(r, "methods", set())}
    assert ("/api/explain/with-schema", "POST") in paths
    assert ("/api/sessions/with-schema", "PUT") in paths
