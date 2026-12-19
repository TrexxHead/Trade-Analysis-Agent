"""S0.08: every one of the review's 161 items is mapped to proof, deferred with a reason and a trigger, or excluded
with a reason. Evidence must exist (a path, or path::test that is really defined in that file)."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MAP = yaml.safe_load((ROOT / "docs" / "implementation" / "review_map.yaml").read_text())["items"]
TASKS = {t["id"] for t in yaml.safe_load((ROOT / "docs" / "implementation" / "tasks.yaml").read_text())["tasks"]}
EXPECTED = ([f"A{i:02d}" for i in range(1, 47)] + [f"B{i:02d}" for i in range(1, 34)] + [f"C{i:02d}" for i in range(1, 22)]
            + [f"D{i:02d}" for i in range(1, 47)] + [f"E{i:02d}" for i in range(1, 16)])


def test_all_161_ids_once_in_order():
    assert len(EXPECTED) == 161
    assert [m["id"] for m in MAP] == EXPECTED


def test_every_item_has_a_valid_outcome_and_what_it_needs():
    for m in MAP:
        assert m["review"] in ("adopt", "test", "adapt", "defer", "exclude"), m["id"]
        assert m["outcome"] in ("covered", "deferred", "excluded"), m["id"]
        if m["outcome"] == "covered":
            assert m.get("evidence"), f"{m['id']}: covered needs evidence"
        if m["outcome"] == "deferred":
            assert m.get("reason") and m.get("trigger"), f"{m['id']}: deferred needs a reason and a trigger"
        if m["outcome"] == "excluded":
            assert m.get("reason"), f"{m['id']}: excluded needs a reason"
        for t in m.get("tasks") or []:
            assert t in TASKS, f"{m['id']}: unknown task {t}"


def test_every_piece_of_evidence_exists():
    for m in MAP:
        for ev in m.get("evidence") or []:
            path, _, test = ev.partition("::")
            f = ROOT / path
            assert f.exists(), f"{m['id']}: {path} missing"
            if test:
                assert re.search(rf"^def {re.escape(test)}\(", f.read_text(), re.M), f"{m['id']}: {ev} not defined"


def test_review_exclusions_are_never_quietly_built_and_nothing_crosses_the_boundary():
    by = {m["id"]: m for m in MAP}
    for i in ("A02", "B22", "B27", "C14", "C20", "E01", "E05", "E13", "E15"):
        assert by[i]["outcome"] == "excluded"
    assert by["E13"]["evidence"] == ["tests/test_no_order_paths.py"]          # execution stays out, with its guard
    assert by["A25"]["outcome"] == "covered" and "your limits stay" in by["A25"]["note"]   # no new risk default


def test_gaps_found_here_were_built_and_counts_add_up():
    built = sorted(m["id"] for m in MAP if m.get("built"))
    assert built == ["A27", "A28", "A29", "A31"]
    counts = {o: sum(1 for m in MAP if m["outcome"] == o) for o in ("covered", "deferred", "excluded")}
    assert sum(counts.values()) == 161
    doc = (ROOT / "docs" / "KORA-IMPLEMENTATION.md").read_text()
    assert f"{counts['covered']} covered, {counts['deferred']} deferred, {counts['excluded']} excluded" in doc
