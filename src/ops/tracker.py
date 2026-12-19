"""Implementation tracker checker (brief S0: coverage and sequencing).

The authoritative record is docs/implementation/tasks.yaml. This module checks it:

* every requirement maps to at least one task, every task reference exists, IDs are unique;
* no dependency cycles;
* no false completion: VERIFIED needs evidence that exists, a proof stamp, every prerequisite VERIFIED and
  consistent claims (code -> tests -> integration -> evidence -> release, each tracked separately);
* no stale proof: a VERIFIED task records a content hash of the files its proof covers; if any of them changed
  since, the proof is stale and the task must be re-verified;
* exclusions carry a scope reason, and missing time, money, data or access is never accepted as one.

Counts by state are reported with exclusions kept separate, and the verified share is never rounded up to 100%
while anything is unresolved.
"""
from __future__ import annotations

import hashlib
import re
import os
import subprocess
from datetime import date

STATES = ("OPEN", "READY", "IN PROGRESS", "BLOCKED", "FAILED", "AWAITING EVIDENCE", "VERIFIED")
CLAIMS = ("code", "tests", "integration", "evidence", "release")       # each: true | false | "n/a"
BAD_EXCLUSION_WORDS = ("time", "money", "budget", "data", "access", "cost", "later", "busy")


def load(path: str) -> dict:
    import yaml
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def save(path: str, data: dict) -> None:
    import yaml
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, width=120)


def content_hash(paths: list[str], root: str) -> str | None:
    """sha256 over the listed files (path + bytes, sorted). None if a file is missing."""
    h = hashlib.sha256()
    for p in sorted(paths or []):
        fp = os.path.join(root, p)
        if not os.path.isfile(fp):
            return None
        h.update(p.encode())
        with open(fp, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def git_rev(root: str) -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except Exception:
        return None


def _evidence_paths(t: dict) -> list[str]:
    out = []
    for e in t.get("evidence") or []:
        p = str(e).split("::", 1)[0].strip()
        if p and not p.startswith(("http", "manual:", "pc:")):
            out.append(p)
    return out


def _cycles(tasks: dict) -> list[list[str]]:
    seen, stack, found = {}, [], []

    def visit(n):
        seen[n] = 1
        stack.append(n)
        for m in tasks.get(n, {}).get("needs") or []:
            if m not in tasks:
                continue
            if seen.get(m) == 1:
                found.append(stack[stack.index(m):] + [m])
            elif not seen.get(m):
                visit(m)
        stack.pop()
        seen[n] = 2

    for n in tasks:
        if not seen.get(n):
            visit(n)
    return found


def check(data: dict, root: str = ".") -> dict:
    issues: list[dict] = []

    def bad(kind, ref, msg):
        issues.append({"kind": kind, "ref": ref, "message": msg})

    raw = data.get("tasks") or []
    tasks: dict = {}
    for t in raw:
        tid = t.get("id")
        if not tid:
            bad("missing_id", "?", f"a task has no id: {t.get('title')}")
            continue
        if tid in tasks:
            bad("duplicate_id", tid, "id used twice")
        tasks[tid] = t
    excl = {e.get("id"): e for e in data.get("exclusions") or []}

    # references
    for tid, t in tasks.items():
        st = t.get("status")
        if st not in STATES:
            bad("bad_status", tid, f"unknown status {st!r}")
        for m in t.get("needs") or []:
            if m not in tasks and m not in excl:
                bad("missing_ref", tid, f"prerequisite {m} does not exist")
    for req in data.get("requirements") or []:
        rid = req.get("id")
        refs = req.get("tasks") or []
        if not refs:
            bad("unmapped_requirement", rid, "requirement has no task")
        for m in refs:
            if m not in tasks and m not in excl:
                bad("missing_ref", rid, f"requirement points at missing task {m}")
    for c in _cycles(tasks):
        bad("cycle", c[0], "dependency cycle: " + " -> ".join(c))

    # exclusions need a scope reason that isn't lack of time/money/data/access
    for eid, e in excl.items():
        why = str(e.get("reason") or "").strip().lower()
        if not why:
            bad("exclusion_no_reason", eid, "exclusion without a documented scope reason")
        elif any(w in why.split() for w in BAD_EXCLUSION_WORDS) and "scope" not in why:
            bad("exclusion_bad_reason", eid, "missing time, money, data or access is not an exclusion: keep it open")

    # completion and staleness
    stale = []
    for tid, t in tasks.items():
        cl = t.get("claims") or {}
        for k in cl:
            if k not in CLAIMS:
                bad("bad_claim", tid, f"unknown claim {k}")
        # a later claim can't be true while an earlier applicable one is false
        chain = [cl.get(k) for k in CLAIMS]
        for i, v in enumerate(chain):
            if v is True and any(x is False for x in chain[:i]):
                bad("claim_order", tid, f"claim '{CLAIMS[i]}' is true while an earlier one is false")
                break
        if t.get("waived"):
            bad("waived_test", tid, "a test was waived: not verifiable")
        if t.get("status") != "VERIFIED":
            continue
        ev = t.get("evidence") or []
        if not ev:
            bad("false_completion", tid, "VERIFIED without evidence")
        for p in _evidence_paths(t):
            if not os.path.exists(os.path.join(root, p)):
                bad("false_completion", tid, f"evidence {p} does not exist")
        if cl.get("tests") is False or cl.get("code") is False:
            bad("false_completion", tid, "VERIFIED while code or tests are not done")
        for m in t.get("needs") or []:
            if m in tasks and tasks[m].get("status") != "VERIFIED":
                bad("false_completion", tid, f"VERIFIED while prerequisite {m} is {tasks[m].get('status')}")
        proof = t.get("proof") or {}
        if not proof.get("hash"):
            bad("false_completion", tid, "VERIFIED without a proof stamp (run the checker with --stamp)")
        else:
            cur = content_hash(t.get("paths") or [], root)
            if cur != proof["hash"]:
                stale.append(tid)
                bad("stale_proof", tid, "files behind this proof changed since it was verified: re-verify")

    counts = {s: 0 for s in STATES}
    for t in tasks.values():
        if t.get("status") in counts:
            counts[t["status"]] += 1
    total = sum(counts.values())
    ver = counts["VERIFIED"] - len([s for s in stale if tasks[s].get("status") == "VERIFIED"])
    pct = (100.0 * ver / total) if total else 0.0
    if ver < total:
        pct = min(pct, 99.9)
    errors = [i for i in issues if i["kind"] != "stale_proof"]
    return {"issues": issues, "errors": errors, "stale": stale, "counts": counts, "excluded": len(excl),
            "total": total, "verified_effective": ver, "verified_pct": round(pct, 1),
            "requirements": len(data.get("requirements") or []), "ok": not errors and not stale}


def stamp(data: dict, ids: list[str], root: str, env: str, today: str | None = None) -> list[str]:
    """Record the proof for VERIFIED tasks: content hash of their paths, git revision, environment and date."""
    done = []
    rev = git_rev(root)
    for t in data.get("tasks") or []:
        if t.get("id") in ids or ("*" in ids and t.get("status") == "VERIFIED"):
            h = content_hash(t.get("paths") or [], root)
            if h is None:
                raise ValueError(f"{t['id']}: a file in paths is missing")
            t["proof"] = {"hash": h, "rev": rev, "env": env, "date": today or date.today().isoformat()}
            done.append(t["id"])
    return done


def render(res: dict) -> str:
    c = res["counts"]
    lines = [f"Tasks: {res['total']} · requirements: {res['requirements']} · excluded (separate): {res['excluded']}",
             "By state: " + " · ".join(f"{k} {v}" for k, v in c.items() if v),
             f"Verified (effective, stale proofs excluded): {res['verified_effective']}/{res['total']} "
             f"({res['verified_pct']}%)"]
    if res["errors"]:
        lines.append(f"Errors ({len(res['errors'])}):")
        lines += [f"  - [{i['kind']}] {i['ref']}: {i['message']}" for i in res["errors"][:40]]
    if res["stale"]:
        lines.append("Stale proofs: " + ", ".join(res["stale"]))
    if not res["errors"] and not res["stale"]:
        lines.append("Structure OK: no missing IDs, cycles, false completions or stale proofs.")
    return "\n".join(lines)


def mark(data: dict, tid: str, status: str, evidence: list[str] | None = None, paths: list[str] | None = None,
         claims: dict | None = None, **extra) -> dict:
    """Set a task's status and proof inputs (the proof itself is recorded by stamp())."""
    if status not in STATES:
        raise ValueError(status)
    for t in data.get("tasks") or []:
        if t.get("id") == tid:
            t["status"] = status
            if evidence is not None:
                t["evidence"] = evidence
            if paths is not None:
                t["paths"] = paths
            t["claims"] = claims or ({"code": True, "tests": True, "integration": "n/a", "evidence": "n/a", "release": "n/a"}
                                     if status == "VERIFIED" else t.get("claims") or {})
            t.update(extra)
            if status != "VERIFIED":
                t.pop("proof", None)
            return t
    raise KeyError(tid)


def _expand(ref: str) -> list[str]:
    """'S1.02–S1.05' -> S1.02, S1.03, S1.04, S1.05 (same stage, two-digit numbers); 'S3.12' -> [S3.12]."""
    m = re.fullmatch(r"(S\d+)\.(\d+)\s*[–-]\s*(?:S\d+\.)?(\d+)", ref.strip())
    if m:
        return [f"{m.group(1)}.{n:02d}" for n in range(int(m.group(2)), int(m.group(3)) + 1)]
    return [ref.strip()]


def signoff(text: str, data: dict, res: dict | None = None) -> str:
    """Tick a sign-off line '- [ ] ... *(S1.02–S1.05, S1.08)*' only when every task it names is effectively VERIFIED
    (stale proofs don't count); untick it otherwise. Lines naming an unknown ID stay unticked."""
    stale = set((res or {}).get("stale") or [])
    st = {t.get("id"): t.get("status") for t in data.get("tasks") or []}

    def one(m):
        ids = [i for part in m.group(3).split(",") for i in _expand(part)]
        ok = bool(ids) and all(st.get(i) == "VERIFIED" and i not in stale for i in ids)
        return f"{m.group(1)}[{'x' if ok else ' '}]{m.group(2)}*({m.group(3)})*"
    return re.sub(r"^(- )\[[ x]\](.*?)\*\(((?:S\d+\.\d+[^)]*))\)\*", one, text, flags=re.M)
