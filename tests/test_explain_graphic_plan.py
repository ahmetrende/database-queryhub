"""The Plan view contract carries the numbers of the graphic plan.

POST /explain flattens the PostgreSQL JSON plan into a node list. The list
view reads {d, op, detail, warn}. The tree view also reads id, parent, the
costs, the row estimate, the relation and index, the join type and costPct.
These tests pin the new fields and check that the old fields do not change.
"""
import pytest

from queryhub import config as cfg
from queryhub.web import routes_queries


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    # Every bot_config read gets its default. No metadata DB in a unit test.
    monkeypatch.setattr(cfg, "get_int", lambda key, default: default)
    monkeypatch.setattr(cfg, "get_setting", lambda key, default=None: default)


def _plan():
    """Limit -> Hash Join -> (Seq Scan orders, Hash -> Index Scan users)."""
    return {
        "Node Type": "Limit", "Startup Cost": 5.5, "Total Cost": 100.0,
        "Plan Rows": 10, "Plan Width": 48,
        "Plans": [{
            "Node Type": "Hash Join", "Join Type": "Inner",
            "Startup Cost": 5.5, "Total Cost": 90.0,
            "Plan Rows": 1000, "Plan Width": 48,
            "Plans": [
                {"Node Type": "Seq Scan", "Relation Name": "orders",
                 "Startup Cost": 0.0, "Total Cost": 60.0,
                 "Plan Rows": 200000, "Plan Width": 32},
                {"Node Type": "Hash", "Startup Cost": 4.0, "Total Cost": 20.0,
                 "Plan Rows": 50, "Plan Width": 16,
                 "Plans": [
                     {"Node Type": "Index Scan", "Relation Name": "users",
                      "Index Name": "users_pkey", "Startup Cost": 0.29,
                      "Total Cost": 20.0, "Plan Rows": 50, "Plan Width": 16},
                 ]},
            ],
        }],
    }


def _nodes(root=None, **kw):
    nodes, _cut = routes_queries._explain_nodes(root or _plan(), **kw)
    return nodes


def test_nodes_are_in_pre_order_with_id_and_parent():
    nodes = _nodes()
    assert [n["op"] for n in nodes] == ["Limit", "Hash Join", "Seq Scan", "Hash", "Index Scan"]
    assert [n["id"] for n in nodes] == [0, 1, 2, 3, 4]
    assert [n["parent"] for n in nodes] == [None, 0, 1, 1, 3]
    # The depth agrees with the parent links.
    assert [n["d"] for n in nodes] == [0, 1, 2, 2, 3]


def test_costs_rows_width_relation_index_and_join_type_come_from_the_plan():
    by_op = {n["op"]: n for n in _nodes()}
    scan = by_op["Index Scan"]
    assert scan["startupCost"] == 0.29
    assert scan["totalCost"] == 20.0
    assert scan["planRows"] == 50
    assert scan["planWidth"] == 16
    assert scan["relation"] == "users"
    assert scan["index"] == "users_pkey"
    assert scan["joinType"] is None
    join = by_op["Hash Join"]
    assert join["joinType"] == "Inner"
    assert join["relation"] is None and join["index"] is None


def test_cost_pct_is_the_own_cost_share_of_the_root_total():
    pct = {n["op"]: n["costPct"] for n in _nodes()}
    # Own cost = total - children's total. Root total = 100.
    assert pct == {"Limit": 10.0, "Hash Join": 10.0, "Seq Scan": 60.0,
                   "Hash": 0.0, "Index Scan": 20.0}


def test_own_cost_never_goes_below_zero():
    # A Limit costs less than its child: the planner stops early.
    root = {"Node Type": "Limit", "Total Cost": 4.0, "Plan Rows": 1,
            "Plans": [{"Node Type": "Seq Scan", "Relation Name": "t",
                       "Total Cost": 400.0, "Plan Rows": 9000}]}
    nodes = _nodes(root)
    assert nodes[0]["costPct"] == 0.0
    # The child's share is capped at the whole plan.
    assert nodes[1]["costPct"] == 100.0


def test_a_plan_with_zero_total_cost_gives_zero_percent():
    root = {"Node Type": "Result", "Total Cost": 0.0, "Plan Rows": 1}
    assert _nodes(root)[0]["costPct"] == 0.0


def test_missing_numbers_stay_none_and_bad_children_are_skipped():
    root = {"Node Type": "Append", "Plans": ["junk", {"Node Type": "Result"}]}
    nodes = _nodes(root)
    assert [n["op"] for n in nodes] == ["Append", "Result"]
    assert nodes[0]["totalCost"] is None and nodes[0]["startupCost"] is None
    assert nodes[0]["planWidth"] is None
    assert nodes[1]["parent"] == 0


def test_the_list_fields_keep_their_old_values():
    nodes = _nodes()
    seq = nodes[2]
    assert seq["detail"] == "on orders · rows=200,000 · cost=60"
    assert seq["warn"] is True
    idx = nodes[4]
    assert idx["detail"] == "using users_pkey · on users · rows=50 · cost=20"
    assert idx["warn"] is False


def test_the_node_list_is_capped_and_says_so():
    wide = {"Node Type": "Append", "Total Cost": 10.0, "Plan Rows": 1,
            "Plans": [{"Node Type": "Seq Scan", "Relation Name": f"p{i}",
                       "Total Cost": 1.0, "Plan Rows": 1} for i in range(20)]}
    nodes, cut = routes_queries._explain_nodes(wide, limit=5)
    assert len(nodes) == 5
    assert cut is True
    assert [n["relation"] for n in nodes[1:]] == ["p0", "p1", "p2", "p3"]
    _all, cut_all = routes_queries._explain_nodes(wide, limit=50)
    assert len(_all) == 21 and cut_all is False


def test_a_deep_plan_does_not_hit_the_recursion_limit():
    root = node = {"Node Type": "Materialize", "Total Cost": 1.0, "Plan Rows": 1}
    for _ in range(5000):
        child = {"Node Type": "Materialize", "Total Cost": 1.0, "Plan Rows": 1}
        node["Plans"] = [child]
        node = child
    nodes, cut = routes_queries._explain_nodes(root)
    assert len(nodes) == routes_queries.EXPLAIN_MAX_NODES
    assert cut is True


def test_the_view_keeps_every_old_field_and_adds_total_cost_and_truncated():
    view = routes_queries._explain_view(
        [{"Plan": _plan(), "Planning Time": 0.123}], "SELECT * FROM orders LIMIT 10")
    plan = view["plan"]
    assert plan["planningMs"] == 0.12
    assert plan["rows"] == 10
    assert plan["scan"] == "Limit"
    assert plan["totalCost"] == 100.0
    assert plan["truncated"] is False
    assert len(plan["nodes"]) == 5
    assert all({"d", "op", "detail", "warn"} <= set(n) for n in plan["nodes"])
    assert view["hints"], "the hints stay"
