"""The `fk` column hint keeps the schema of the referenced table, and a
composite foreign key names all its local columns."""
from queryhub.web import mapping


def test_fk_map_keeps_a_written_schema():
    fks = [{"name": "f", "def": "FOREIGN KEY (user_id) REFERENCES app.users(id)"}]
    assert mapping.fk_map(fks) == {"user_id": "app.users.id"}


def test_fk_map_uses_ref_schema_for_a_bare_name():
    fks = [{"name": "f", "def": "FOREIGN KEY (user_id) REFERENCES users(id)", "ref_schema": "public"}]
    assert mapping.fk_map(fks) == {"user_id": "public.users.id"}


def test_fk_map_without_any_schema_stays_bare():
    fks = [{"name": "f", "def": "FOREIGN KEY (user_id) REFERENCES users(id)"}]
    assert mapping.fk_map(fks) == {"user_id": "users.id"}


def test_fk_map_strips_quotes_of_each_part():
    fks = [{"name": "f", "def": 'FOREIGN KEY (order_id) REFERENCES "Sales"."Orders"(id)'}]
    assert mapping.fk_map(fks) == {"order_id": "Sales.Orders.id"}


def test_fk_groups_names_the_columns_of_a_composite_key():
    fks = [
        {"name": "f1", "def": "FOREIGN KEY (tenant, order_id) REFERENCES sales.orders(tenant, id)"},
        {"name": "f2", "def": "FOREIGN KEY (user_id) REFERENCES app.users(id)"},
    ]
    assert mapping.fk_groups(fks) == {"tenant": ["tenant", "order_id"], "order_id": ["tenant", "order_id"]}
    assert mapping.fk_map(fks) == {"tenant": "sales.orders.tenant", "order_id": "sales.orders.id",
                                   "user_id": "app.users.id"}
    assert mapping.fk_groups(None) == {}
