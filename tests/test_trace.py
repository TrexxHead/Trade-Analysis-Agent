"""S0.04 / S8.01: the end-to-end decision trace runs on a sanitized fixture and the two cases differ only where they should."""
import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _mod():
    spec = importlib.util.spec_from_file_location("trace_decision", ROOT / "scripts" / "trace_decision.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_trace_eligible_and_blocked(tmp_path):
    m = _mod()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    ok, bad = m.run_case(tmp_path / "a", True), m.run_case(tmp_path / "b", False)
    steps = [s["step"] for s in ok["steps"]]
    assert steps[:4] == ["fixture", "analysis", "candidate", "decision"] and "backup" in steps and "feedback" in steps
    assert ok["final_status"] == "ELIGIBLE_FOR_REVIEW" and bad["final_status"] != "ELIGIBLE_FOR_REVIEW"
    dec = next(s for s in bad["steps"] if s["step"] == "decision")
    assert "SCOPE_NOT_APPROVED" in dec["reasons"]
    assert next(s for s in ok["steps"] if s["step"] == "backup")["verified"] is True
    assert ok["synthetic"] is True


def test_sandbox_refuses_real_databases():
    from src.ops import sandbox as SB
    from src.store.db import DEFAULT_DB_PATH
    with pytest.raises(RuntimeError):
        SB.env_db(DEFAULT_DB_PATH)


def test_tests_never_write_the_real_databases():
    """S0 finding: a test that forgot to pass a path used to write into data/trades.db."""
    from src.store import candles as CS
    from src.store.db import DEFAULT_DB_PATH, default_db_path, kora_connection
    assert default_db_path() != DEFAULT_DB_PATH
    c = kora_connection()
    path = c.execute("PRAGMA database_list").fetchone()[2]
    c.close()
    assert os.path.realpath(path) != os.path.realpath(DEFAULT_DB_PATH)
    c2 = CS._conn()
    p2 = c2.execute("PRAGMA database_list").fetchone()[2]
    c2.close()
    assert os.path.realpath(p2) != os.path.realpath(CS.DB)


def test_adverse_trace_is_reproducible_and_never_guesses_a_cause(tmp_path):
    """S8.01: the adverse case loses on sim-1.0, records the late, worse fill as read-only evidence, keeps the raw note
    and a versioned correction, and is identical (bar random ids) when re-run."""
    m = _mod()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    r1 = m.run_case(tmp_path / "a", True, adverse=True)
    r2 = m.run_case(tmp_path / "b", True, adverse=True)
    assert r1["fingerprint"] == r2["fingerprint"]
    st = {s["step"]: s for s in r1["steps"]}
    assert r1["case"] == "adverse" and r1["final_status"] == "ELIGIBLE_FOR_REVIEW"
    assert st["paper_outcome"]["status"] == "lost" and st["paper_outcome"]["net_r"] < 0
    assert st["execution_leg"]["adverse_price"] > 0 and st["execution_leg"]["adverse_r"] > 0
    assert "never places" in st["execution_leg"]["source"]
    assert st["cause"]["cause"] in ("unresolved", "user_deviation", "ordinary_variability")
    assert st["feedback"]["raw_note_unchanged"] is True and st["feedback"]["note_version"] == 1
    assert {"decision_id", "reviewer"} <= set(st["feedback"]["links"])
    assert st["backup"]["verified"] is True


def test_committed_traces_match_a_fresh_run(tmp_path):
    import json
    m = _mod()
    for case, (appr, adv) in {"eligible": (True, False), "blocked": (False, False), "adverse": (True, True)}.items():
        (tmp_path / case).mkdir()
        fresh = m.run_case(tmp_path / case, appr, adverse=adv)
        saved = json.loads((ROOT / "docs" / "implementation" / "traces" / f"trace_{case}.json").read_text())
        assert saved["fingerprint"] == fresh["fingerprint"], case
