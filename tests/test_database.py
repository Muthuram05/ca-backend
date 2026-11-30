"""The column upgrade that stands in for migrations. It runs against the live database
on every boot, so the "already upgraded" and "old rows" cases both matter."""

from sqlalchemy import create_engine, inspect, text

from app.database import add_missing_columns


def older_rules_table(tmp_path, rows=()):
    """The rules table as it looked before DM automation added applies_to."""
    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE rules (id VARCHAR(36) PRIMARY KEY, match_type VARCHAR(16))"))
        for rule_id in rows:
            conn.execute(text("INSERT INTO rules (id, match_type) VALUES (:id, 'contains')"), {"id": rule_id})
    return engine


def test_a_missing_column_is_added(tmp_path):
    engine = older_rules_table(tmp_path)
    assert "rules.applies_to" in add_missing_columns(engine)
    assert "applies_to" in {c["name"] for c in inspect(engine).get_columns("rules")}


def test_rules_that_predate_the_column_stay_on_comments(tmp_path):
    """Nobody's existing automation should start answering DMs because we deployed."""
    engine = older_rules_table(tmp_path, rows=["r1"])
    add_missing_columns(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT applies_to FROM rules")).scalar() == "comments"


def test_running_it_again_changes_nothing(tmp_path):
    engine = older_rules_table(tmp_path)
    add_missing_columns(engine)
    assert add_missing_columns(engine) == []


def test_tables_that_do_not_exist_yet_are_skipped(tmp_path):
    """create_all() makes them complete, so there is nothing to alter."""
    engine = create_engine(f"sqlite:///{tmp_path}/empty.db")
    assert add_missing_columns(engine) == []
