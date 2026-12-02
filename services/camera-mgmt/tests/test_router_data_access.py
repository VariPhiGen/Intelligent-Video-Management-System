"""Routers do not build or run SQL; the service layer does.

A router's job is HTTP: parse, authorise, call a service, shape the response.
When queries live in the handler instead, the same lookup gets written five
ways (it had been — "the registered camera with this slug" existed in twenty
places), and none of them can be reused by a background job or tested without
an HTTP request.

What a router MAY still do with its session is unit-of-work: `db.add(row)`,
`db.delete(row)`, `db.commit()`, `db.flush()`, `db.refresh(row)`,
`db.rollback()`. Where the transaction ends is a request-level decision.

What it may NOT do:
  * import query construction from sqlalchemy (select, update, delete, insert,
    func, text, and_, or_, ...). `sqlalchemy.exc` (to catch IntegrityError) and
    `sqlalchemy.ext.asyncio` (the AsyncSession annotation) are fine;
  * call `.execute()`, `.scalar()`, `.scalars()`, `.get()` or `.stream()` on
    the session.

Put the query in backend/services/ (shared camera lookups are in
services/camera_store.py) and call it.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROUTERS = Path(__file__).resolve().parents[1] / "backend" / "routers"

ALLOWED_SQLALCHEMY = {"sqlalchemy.exc", "sqlalchemy.ext.asyncio"}
SESSION_NAMES = {"db", "session"}
QUERY_METHODS = {"execute", "scalar", "scalars", "get", "stream", "stream_scalars"}

def violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module \
                and node.module.split(".")[0] == "sqlalchemy" \
                and node.module not in ALLOWED_SQLALCHEMY:
            names = ", ".join(a.name for a in node.names)
            out.append(f"{path.name}:{node.lineno} imports {names} from {node.module}")
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] == "sqlalchemy" and a.name not in ALLOWED_SQLALCHEMY:
                    out.append(f"{path.name}:{node.lineno} imports {a.name}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in QUERY_METHODS \
                and isinstance(node.func.value, ast.Name) \
                and node.func.value.id in SESSION_NAMES:
            out.append(f"{path.name}:{node.lineno} calls {node.func.value.id}.{node.func.attr}()")
    return out


def _routers() -> list[Path]:
    return sorted(p for p in ROUTERS.glob("*.py") if p.name != "__init__.py")


def test_routers_do_not_query_the_database():
    found = [v for p in _routers() for v in violations(p)]
    assert not found, (
        "Routers must not build or run SQL — move the query into backend/services/ "
        "and call it:\n  " + "\n  ".join(found))


def test_the_checker_sees_a_query(tmp_path):
    """Guard the guard: planted violations must be caught, including a
    function-local import (ptz.py used to import select inside handlers)."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        "from sqlalchemy import select\n"
        "async def h(db):\n"
        "    from sqlalchemy import func\n"
        "    return (await db.execute(select(func.count()))).scalar()\n")
    assert len(violations(planted)) == 3, violations(planted)


def test_unit_of_work_calls_are_allowed(tmp_path):
    ok = tmp_path / "ok.py"
    ok.write_text(
        "from sqlalchemy.exc import IntegrityError\n"
        "from sqlalchemy.ext.asyncio import AsyncSession\n"
        "async def h(db: AsyncSession, row):\n"
        "    db.add(row); await db.flush(); await db.refresh(row)\n"
        "    await db.delete(row); await db.commit(); await db.rollback()\n")
    assert violations(ok) == []
