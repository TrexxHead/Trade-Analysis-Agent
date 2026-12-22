"""Trade execution was removed on purpose.

Kora is analysis-only: she never sends, modifies, cancels or closes an order -
not from the service, the dashboard, Telegram, chat, sync or any script. The
old proposal executor that lived here (and the order calls in
src/ingest/deriv.py and src/ingest/metatrader.py) has been deleted. See
docs/governance/README.md (ADR-001). tests/test_no_order_paths.py fails the
build if order-placement calls come back.

Legacy proposals can still be listed and rejected for the record.
"""
from src.store.db import get_proposal, update_proposal_status

EXECUTION_REMOVED = ("Kora is analysis-only: trade execution was removed. "
                     "Place any trade yourself in your broker terminal.")


def execute_proposal(conn, proposal_id: int, require_demo: bool = True) -> dict:
    raise RuntimeError(EXECUTION_REMOVED)


def reject_proposal(conn, proposal_id: int, note: str | None = None) -> None:
    proposal = get_proposal(conn, proposal_id)
    if proposal is None:
        raise ValueError(f"No proposal with id {proposal_id}")
    if proposal["status"] != "pending":
        raise ValueError(f"Proposal {proposal_id} is not pending (status={proposal['status']})")
    update_proposal_status(conn, proposal_id, "rejected", note=note)
