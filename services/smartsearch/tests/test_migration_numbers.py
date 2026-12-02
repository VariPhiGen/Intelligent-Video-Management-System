"""Each Smart Search migration number names one file.

migrations/migrate.py sorts NNN_*.sql by full filename and records the full
name, so two files sharing a number still each run once — in alphabetical
order, which is an accident, not a decision. 005 and 006 were already taken
twice before this rule existed, and they stay as they are: an applied
migration is recorded by name, so renaming one would run it again.

No new duplicates. A new migration takes the next free number.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"

#: Applied before the rule; renaming them would re-run them. Never add to this.
GRANDFATHERED = {
    "005": {"005_faces.sql", "005_frame_path.sql"},
    "006": {"006_face_model_identity.sql", "006_frame_boxes.sql"},
}


def _by_number() -> dict[str, set[str]]:
    seen: dict[str, set[str]] = defaultdict(set)
    for path in MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"):
        seen[path.name[:3]].add(path.name)
    return seen


def test_no_new_migration_reuses_a_number():
    clashes = {n: sorted(names) for n, names in _by_number().items()
               if len(names) > 1 and names != GRANDFATHERED.get(n)}
    assert not clashes, (
        f"migration numbers used twice: {clashes}. Give the new file the next "
        f"free number ({max(_by_number()):0>3} is the highest in use).")


def test_the_grandfathered_pairs_are_still_exactly_the_applied_files():
    # If one of these is renamed it runs again on every appliance that applied
    # it; if a third file joins the pair, the exception has grown.
    seen = _by_number()
    for number, names in GRANDFATHERED.items():
        assert seen[number] == names
