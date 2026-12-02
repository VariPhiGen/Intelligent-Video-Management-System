"""The face-weights fetcher exists twice and must stay one file.

Both analytics and smartsearch need the OpenCV Zoo face models, both mount the
same `search_models` volume, and neither can import the other: they are
separate images with separate build contexts, so there is nowhere shared to put
this. The answer is a copy — and a copy of a downloader that verifies digests
is exactly the kind of duplication that rots quietly. A digest updated in one
service and not the other does not fail any test in either service; it fails on
an appliance, as a model that silently never installs.

The source is services/smartsearch/index/face_weights.py and the analytics
copy is GENERATED from it by scripts/sync_shared.py (it carries the "do not
edit" banner). This test asserts that, at the root, where a cross-service claim
can actually be checked, so a drifted copy fails the ordinary test run as well
as the shared-sync workflow. If it fails, edit the source and run
`python3 scripts/sync_shared.py` — never edit the copy.

No dependencies, no docker: stdlib and the sync script.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COPIES = (
    ROOT / "services" / "smartsearch" / "index" / "face_weights.py",
    ROOT / "services" / "analytics" / "analytics" / "face_weights.py",
)


def test_both_services_carry_the_fetcher():
    for path in COPIES:
        assert path.is_file(), f"{path.relative_to(ROOT)} is missing"


def test_the_analytics_copy_is_the_sync_output_of_the_source():
    import importlib.util
    spec = importlib.util.spec_from_file_location("sync_shared", ROOT / "scripts" / "sync_shared.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    source, copy = COPIES
    assert any(src == source and copy in dests for src, dests in sync.ARTIFACTS), (
        "face_weights.py is no longer in scripts/sync_shared.py's ARTIFACTS")
    assert copy.read_text(encoding="utf-8") == sync.rendered(source), (
        "services/analytics/analytics/face_weights.py has drifted from "
        "services/smartsearch/index/face_weights.py — run "
        "`python3 scripts/sync_shared.py`.")


def test_the_digests_are_pinned_and_look_like_sha256():
    # The fetch is only as safe as these. A placeholder or a truncated digest
    # would turn "verified download" into "download".
    import re
    text = COPIES[0].read_text(encoding="utf-8")
    digests = re.findall(r'"([0-9a-f]{64})"', text)
    assert len(digests) >= 2, "expected a pinned sha256 per shipped model"
