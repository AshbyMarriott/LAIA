"""Keep pytest away from databases that hold real data.

The `engine` fixture drops every table, and conftest only sets DATABASE_URL when it is unset,
so an exported URL for the real database would otherwise be wiped. Same rule as
scripts/check.py: the database name must contain "test".
"""

from __future__ import annotations

from sqlalchemy.engine import make_url


def unsafe_test_database_reason(database_url: str) -> str | None:
    """Why pytest must not use this database, or None if its name marks it as disposable."""
    name = make_url(database_url).database or ""
    if "test" in name.lower():
        return None
    return (
        f"Refusing to run: tests drop every table, and database {name!r} doesn't look "
        'disposable. Point DATABASE_URL at a database with "test" in its name, such as '
        "postgresql+asyncpg://laia:laia@localhost:5433/laia_test."
    )
