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


def older_accounts_table(tmp_path, rows=()):
    """The accounts table as it looked before we recorded the subscribed fields."""
    engine = create_engine(f"sqlite:///{tmp_path}/accounts.db")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE accounts (ig_user_id VARCHAR(64) PRIMARY KEY, username VARCHAR(64))"))
        for name in rows:
            conn.execute(text("INSERT INTO accounts VALUES (:id, :name)"), {"id": name, "name": name})
    return engine


def test_older_accounts_are_not_assumed_broken(tmp_path):
    """token_invalid has to default to false, or every existing account would wake up
    showing a "log in again" banner it does not need."""
    engine = older_accounts_table(tmp_path, rows=["creator"])
    add_missing_columns(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT token_invalid FROM accounts")).scalar() in (0, False)


def test_accounts_connected_before_the_column_count_as_out_of_date(tmp_path):
    """Blank is what makes maintenance re-subscribe them: it cannot match any field list,
    so an account connected before this existed is picked up on the next run."""
    engine = older_accounts_table(tmp_path, rows=["creator"])
    assert "accounts.subscribed_fields" in add_missing_columns(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT subscribed_fields FROM accounts")).scalar() == ""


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
