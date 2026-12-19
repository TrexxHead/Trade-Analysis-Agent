"""The implementation tracker checker (brief S0, coverage check) and the real tracker's structure."""
import os

from src.ops import tracker as T

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _base(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "test_a.py").write_text("def test(): pass\n")
    t1 = {"id": "S0.01", "title": "a", "status": "VERIFIED", "needs": [], "evidence": ["test_a.py"], "paths": ["a.py"],
          "claims": {"code": True, "tests": True, "integration": "n/a", "evidence": "n/a", "release": False}}
    t2 = {"id": "S0.02", "title": "b", "status": "OPEN", "needs": ["S0.01"], "claims": {"code": False}}
    data = {"requirements": [{"id": "R1", "tasks": ["S0.01"]}, {"id": "R2", "tasks": ["S0.02"]}], "tasks": [t1, t2]}
    T.stamp(data, ["S0.01"], str(tmp_path), "test")
    return data


def kinds(res):
    return {i["kind"] for i in res["issues"]}


def test_clean_tracker_passes(tmp_path):
    res = T.check(_base(tmp_path), str(tmp_path))
    assert res["ok"] and not res["issues"]
    assert res["verified_pct"] == 50.0


def test_missing_id_and_unmapped_requirement(tmp_path):
    d = _base(tmp_path)
    d["tasks"][1]["needs"] = ["S9.99"]
    d["requirements"].append({"id": "R3", "tasks": []})
    res = T.check(d, str(tmp_path))
    assert {"missing_ref", "unmapped_requirement"} <= kinds(res) and not res["ok"]


def test_circular_dependency(tmp_path):
    d = _base(tmp_path)
    d["tasks"][0]["needs"] = ["S0.02"]
    res = T.check(d, str(tmp_path))
    assert "cycle" in kinds(res)


def test_false_completion(tmp_path):
    d = _base(tmp_path)
    d["tasks"][1].update(status="VERIFIED", evidence=[])            # no evidence, no proof stamp
    res = T.check(d, str(tmp_path))
    assert "false_completion" in kinds(res)
    d = _base(tmp_path)
    d["tasks"][0]["needs"] = ["S0.02"]                              # verified on top of an open prerequisite
    d["tasks"][1]["needs"] = []
    res = T.check(d, str(tmp_path))
    assert any(i["kind"] == "false_completion" and "prerequisite" in i["message"] for i in res["issues"])
    d = _base(tmp_path)
    d["tasks"][0]["evidence"] = ["missing_test.py"]
    assert "false_completion" in kinds(T.check(d, str(tmp_path)))


def test_stale_proof(tmp_path):
    d = _base(tmp_path)
    (tmp_path / "a.py").write_text("x = 2\n")                       # code changed after the proof
    res = T.check(d, str(tmp_path))
    assert res["stale"] == ["S0.01"] and not res["ok"]
    assert res["verified_effective"] == 0


def test_claim_order_and_bad_exclusion(tmp_path):
    d = _base(tmp_path)
    d["tasks"][1]["claims"] = {"code": False, "tests": True}
    d["exclusions"] = [{"id": "X1", "reason": "no time"}, {"id": "X2", "reason": ""}]
    res = T.check(d, str(tmp_path))
    assert {"claim_order", "exclusion_bad_reason", "exclusion_no_reason"} <= kinds(res)


def test_never_reports_100_while_open(tmp_path):
    d = _base(tmp_path)
    d["tasks"] = d["tasks"] * 1 + [dict(d["tasks"][0], id=f"S0.{i:02d}") for i in range(3, 1003)]
    d["requirements"] = [{"id": "R", "tasks": ["S0.01"]}]
    T.stamp(d, ["*"], str(tmp_path), "test")
    res = T.check(d, str(tmp_path))
    assert res["verified_pct"] < 100


def test_real_tracker_structure():
    """The repository's own tracker: no missing IDs, cycles, unmapped requirements or false completions.
    (Stale proofs are reported by scripts/check_implementation.py; they mean 're-verify', not 'broken'.)"""
    data = T.load(os.path.join(ROOT, "docs", "implementation", "tasks.yaml"))
    res = T.check(data, ROOT)
    assert not res["errors"], T.render(res)
    assert res["requirements"] >= 60 and res["total"] >= 60


def test_signoff_ticks_only_when_every_named_task_is_verified():
    from src.ops import tracker as T
    data = {"tasks": [{"id": "S1.02", "status": "VERIFIED"}, {"id": "S1.03", "status": "VERIFIED"},
                      {"id": "S1.04", "status": "OPEN"}, {"id": "S1.08", "status": "VERIFIED"}]}
    text = ("- [x] A *(S1.02–S1.04, S1.08)*\n"
            "- [ ] B *(S1.02, S1.03)*\n"
            "- [ ] C *(S1.08)*\n"
            "- [ ] D *(S9.99)*\n")
    out = T.signoff(text, data, {"stale": ["S1.08"]}).splitlines()
    assert out[0].startswith("- [ ] A")          # S1.04 is open: unticked even though it was ticked
    assert out[1].startswith("- [x] B")
    assert out[2].startswith("- [ ] C")          # stale proof doesn't count
    assert out[3].startswith("- [ ] D")          # unknown id never ticks
