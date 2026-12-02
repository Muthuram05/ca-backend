from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base


def make_engine(database_url: str) -> Engine:
    if database_url.startswith("sqlite"):
        engine = create_engine(database_url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _enable_foreign_keys(conn, _record):  # SQLite ignores ON DELETE CASCADE otherwise
            conn.execute("PRAGMA foreign_keys=ON")

        return engine

    return create_engine(
        database_url,
        # Free Postgres tiers allow few connections; keep the pool small
        pool_size=3,
        max_overflow=2,
        pool_pre_ping=True,
        pool_recycle=300,
        # Supabase's transaction pooler (port 6543) doesn't support prepared statements
        connect_args={"prepare_threshold": None},
    )


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


# Columns added after the first release. This project has no migration tool, and
# create_all() only creates missing *tables* - it leaves an existing table untouched.
# Without this an upgraded deployment would start and then fail on every query.
ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "accounts": {
        "subscribed_fields": "VARCHAR(255) NOT NULL DEFAULT ''",
        "token_invalid": "BOOLEAN NOT NULL DEFAULT false",
        "user_id": "VARCHAR(36) REFERENCES users(id) ON DELETE SET NULL",
        "reply_cooldown_minutes": "INTEGER NOT NULL DEFAULT 0",
        "blocked_words": "JSON NOT NULL DEFAULT '[]'",
        "blocked_users": "JSON NOT NULL DEFAULT '[]'",
        "moderation_words": "JSON NOT NULL DEFAULT '[]'",
        "moderation_action": "VARCHAR(8) NOT NULL DEFAULT 'hide'",
        "hide_links": "BOOLEAN NOT NULL DEFAULT false",
        "hide_mention_spam": "BOOLEAN NOT NULL DEFAULT false",
        "hide_repeats": "BOOLEAN NOT NULL DEFAULT false",
        "hide_blocked_users": "BOOLEAN NOT NULL DEFAULT false",
    },
    "rules": {
        "applies_to": "VARCHAR(16) NOT NULL DEFAULT 'comments'",
        "once_per_person": "BOOLEAN NOT NULL DEFAULT false",
        "action": "VARCHAR(8) NOT NULL DEFAULT 'reply'",
        "catches": "JSON NOT NULL DEFAULT '[]'",
    },
    "activity": {
        "source": "VARCHAR(8) NOT NULL DEFAULT 'comment'",
        "message_id": "VARCHAR(255)",
        "sender_id": "VARCHAR(64)",
    },
}


def add_missing_columns(engine: Engine) -> list[str]:
    """Add any column in ADDED_COLUMNS that an existing table doesn't have yet."""
    inspector = inspect(engine)
    added = []
    for table, columns in ADDED_COLUMNS.items():
        if not inspector.has_table(table):
            continue  # create_all() just made it, with every column
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, ddl in columns.items():
            if name in existing:
                continue
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            added.append(f"{table}.{name}")
    return added


def create_tables(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    add_missing_columns(engine)
