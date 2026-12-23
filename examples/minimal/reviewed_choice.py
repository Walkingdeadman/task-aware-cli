"""Saved predictions can inform a reviewer. Only a live approval permits submission."""
import json
import tempfile
from dataclasses import asdict, dataclass, field
from typing import Optional

from task_aware import ActionSpec, ParamSpec, TaskEngine, TaskStore, TransitionResult


@dataclass(frozen=True)
class Scope:
    ticket: str
    revision: str
    policy: str


@dataclass(frozen=True)
class Approval:
    scope: Scope
    team: str
    expires: int


@dataclass
class Desk:
    """Trusted, single-threaded fixture. A real receiver must check and insert atomically."""
    current: Scope
    approval: Optional[Approval] = None
    now: int = 0
    assignments: dict = field(default_factory=dict)
    receipts: dict = field(default_factory=dict)

    def live(self, scope):
        a = self.approval
        if (a and a.scope == self.current and asdict(a.scope) == scope
                and all(isinstance(v, str) and v.strip() for v in scope.values())
                and a.team in ("IT", "Finance", "Travel")
                and type(a.expires) is int and self.now < a.expires):
            return asdict(a)
        return None

    def accept(self, scope, reviewed, intent):
        # Compare again at the receiver. An action listing can already be stale.
        if not reviewed or self.live(scope) != reviewed:
            return "REVIEW_REQUIRED"
        ticket = self.current.ticket
        if ticket in self.receipts or ticket in self.assignments:
            return "ALREADY_EXISTS"
        self.assignments[ticket] = self.approval.team
        self.receipts[ticket] = (intent, self.approval)
        return None


def build_engine(root, desk, *, lose_ack=False):
    def check(task, _):
        approval = desk.live(task.scenario["scope"])
        return TransitionResult("ready" if approval else "await_review",
                                effect_delivered=False, facts={"reviewed": approval},
                                error_code=None if approval else "REVIEW_REQUIRED")

    def submit(task, _):
        intent = task.pending_action["id"]
        error = desk.accept(task.scenario["scope"], task.facts["reviewed"], intent)
        if error:
            return TransitionResult("await_review", effect_delivered=False, facts={"reviewed": None},
                                    failed=error == "ALREADY_EXISTS", error_code=error)
        if lose_ack:
            return TransitionResult("ready", effect_delivered=False, outcome_unknown=True)
        return TransitionResult("submitted", facts={"intent": intent})

    def actions(task):
        if task.write_locked or task.reverify_failed or task.state == "submitted":
            return []
        if (task.state == "ready" and task.facts.get("reviewed")
                and desk.live(task.scenario["scope"]) == task.facts["reviewed"]):
            return [ActionSpec("submit", "Submit the reviewed team", submit,
                               params=ParamSpec(), requires_explicit_gate=True)]
        return [ActionSpec("check", "Read independent approval", check,
                           side_effect="read", params=ParamSpec())]

    def verify(task):
        # Check the actual receipt even if approval has since expired.
        intent = (task.pending_action or task.accepted_action or {}).get("id") or task.facts.get("intent")
        ticket = task.scenario["scope"]["ticket"]
        receipt = desk.receipts.get(ticket)
        if (intent and receipt and receipt[0] == intent
                and desk.assignments.get(ticket) == receipt[1].team
                and asdict(receipt[1]) == task.facts.get("reviewed")):
            return True, "reviewed assignment confirmed", {"intent": intent}
        return False, "NO_MATCH: reviewed assignment unconfirmed", {}

    return TaskEngine(TaskStore(root), "await_review", actions, verify, auto_advance=False)


def demo():
    # Recorded p36 predictions. The independent approval below is simulated.
    scope = Scope("p36", "r1", "routing-v1")
    desk = Desk(scope)
    with tempfile.TemporaryDirectory() as root:
        engine = build_engine(root, desk)
        engine.create("Assign ticket", {"scope": asdict(scope), "suggestions": ["IT", "IT"]},
                      task_id=scope.ticket)
        blocked = engine.act(scope.ticket, "check")
        desk.approval = Approval(scope, "Travel", expires=10)
        engine.act(scope.ticket, "check")
        resumed = build_engine(root, desk, lose_ack=True)
        sent = resumed.act(scope.ticket, "submit")
        verified = build_engine(root, desk).verify(scope.ticket)
        return {"before_review": blocked["err"], "accepted_team": desk.assignments[scope.ticket],
                "acknowledged": sent["ed"], "verified": verified["gv"], "tickets": len(desk.assignments)}


if __name__ == "__main__":
    print(json.dumps(demo()))
