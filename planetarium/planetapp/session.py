"""In-memory session state machine: calibration, validation and corrections.

History is append-only.  On-site validated machines can never be silently
re-flagged: a correction that cannot preserve their verified geometry fails
with an explicit, inclusion-minimal set of validations that must be released.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from .model import Problem, apply_patch, parse_problem
from .rational import RationalError, fingerprint
from .solver import PreparedProblem, SolverResult, solve
from .verification import build_report


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or None

    def body(self) -> dict:
        out = {"error": {"code": self.code, "message": self.message}}
        if self.extra:
            out["error"].update(self.extra)
        return out


@dataclass
class ValidationRecord:
    machine_id: str
    candidate_id: str
    version: int
    evidence_fingerprint: str
    edge_ids: list[str]
    edges_evidence: dict


@dataclass
class Snapshot:
    version: int
    problem: Problem
    result: SolverResult
    report: dict | None
    prepared: PreparedProblem
    validations: dict[str, ValidationRecord]
    published: bool
    note: str


@dataclass
class Session:
    session_id: str
    lock: threading.RLock = field(default_factory=threading.RLock)
    snapshots: list[Snapshot] = field(default_factory=list)

    @property
    def current(self) -> Snapshot:
        return self.snapshots[-1]


class SessionStore:
    def __init__(self):
        self._sessions: dict[str, Session] = {}
        self._global = threading.RLock()

    def create(self, problem_raw: dict) -> tuple[str, Snapshot]:
        problem = parse_problem(problem_raw)
        result = solve(problem)
        session_id = uuid.uuid4().hex
        snapshot = Snapshot(
            version=1,
            problem=problem,
            result=result,
            report=None,
            prepared=PreparedProblem(problem),
            validations={},
            published=False,
            note="initial calibration",
        )
        if result.feasible:
            snapshot.report = build_report(problem, result.assignment, snapshot.prepared)
        session = Session(session_id=session_id, snapshots=[snapshot])
        with self._global:
            self._sessions[session_id] = session
        return session_id, snapshot

    def get(self, session_id: str) -> Session:
        with self._global:
            session = self._sessions.get(session_id)
        if session is None:
            raise ApiError(404, "session_not_found",
                           f"session {session_id!r} does not exist")
        return session

    def list_ids(self) -> list[str]:
        with self._global:
            return sorted(self._sessions)


def check_version(session: Session, expected: str | None) -> None:
    if expected is None:
        return
    current = str(session.current.version)
    if expected.strip('"') != current:
        raise ApiError(
            409,
            "version_conflict",
            f"request expected version {expected!r} but current version is {current}",
            {"expected": expected, "current_version": session.current.version},
        )


def preview_body(snapshot: Snapshot) -> dict:
    result = snapshot.result
    body: dict[str, Any] = {
        "version": snapshot.version,
        "session_published": snapshot.published,
        "feasible": result.feasible,
        "validated_machines": sorted(snapshot.validations),
    }
    if result.feasible:
        body.update(
            {
                "assignment": result.assignment,
                "candidate_id_tuple": result.candidate_id_tuple,
                "retained_edges": result.retained_edges,
                "dropped_optional_edges": result.dropped_optional_edges,
                "optional_weight": result.optional_weight,
                "changed_machines_vs_previous": result.changed_machines,
                "layout_fingerprint": fingerprint(
                    {"assignment": result.assignment,
                     "retained_edges": result.retained_edges}
                ),
            }
        )
    else:
        body.update(
            {
                "conflict_categories": result.conflict_categories,
                "conflicts": result.conflicts,
            }
        )
    return body


def confirm_layout(session: Session, expected_version: str | None) -> Snapshot:
    with session.lock:
        check_version(session, expected_version)
        snapshot = session.current
        if not snapshot.result.feasible:
            raise ApiError(
                422, "no_feasible_layout",
                "cannot confirm: hard constraints have no feasible assignment",
                {"conflict_categories": snapshot.result.conflict_categories},
            )
        snapshot.published = True
        return snapshot


def validate_machine(
    session: Session, machine_id: str, expected_version: str | None
) -> dict:
    with session.lock:
        check_version(session, expected_version)
        snapshot = session.current
        if not snapshot.result.feasible:
            raise ApiError(422, "no_feasible_layout",
                           "cannot validate against an infeasible layout")
        if machine_id not in snapshot.problem.machines:
            raise ApiError(404, "machine_not_found",
                           f"machine {machine_id!r} does not exist")
        assignment = snapshot.result.assignment
        cid = assignment[machine_id]

        # Re-derive the exact on-site evidence from the current geometry.
        report = snapshot.report or build_report(
            snapshot.problem, assignment, snapshot.prepared
        )
        machine_report = next(
            m for m in report["machines"] if m["machine_id"] == machine_id
        )
        if machine_report["forbidden_zone_intersections"]:
            raise ApiError(
                422, "validation_failed_forbidden_zone",
                f"machine {machine_id} enters a forbidden zone interior",
                {"zones": machine_report["forbidden_zone_intersections"]},
            )
        related_edges = [
            e for e in report["edges"]
            if machine_id in e["machines"] and e["passes"]
        ]
        failing = [
            e["edge_id"]
            for e in report["edges"]
            if machine_id in e["machines"] and not e["passes"]
        ]
        if failing:
            raise ApiError(
                422, "validation_failed_edges",
                f"machine {machine_id} has failing seam edges: {failing}",
                {"failing_edges": failing},
            )
        if not related_edges:
            raise ApiError(
                422, "validation_without_edges",
                f"machine {machine_id} participates in no retained edge; "
                "there is no seam geometry to validate",
            )
        edge_ids = sorted(e["edge_id"] for e in related_edges)
        evidence = _machine_evidence(
            machine_report, related_edges, edge_ids
        )
        record = ValidationRecord(
            machine_id=machine_id,
            candidate_id=cid,
            version=snapshot.version,
            evidence_fingerprint=fingerprint(evidence),
            edge_ids=edge_ids,
            edges_evidence=evidence["edges"],
        )
        snapshot.validations[machine_id] = record
        return _validation_body(record, snapshot.version)


def revoke_validation(
    session: Session, machine_id: str, expected_version: str | None
) -> dict:
    with session.lock:
        check_version(session, expected_version)
        snapshot = session.current
        if machine_id not in snapshot.validations:
            raise ApiError(404, "validation_not_found",
                           f"machine {machine_id!r} has no validation record")
        removed = snapshot.validations.pop(machine_id)
        return {
            "released_machine_id": removed.machine_id,
            "version": snapshot.version,
            "remaining_validations": sorted(snapshot.validations),
        }


def _machine_evidence(
    machine_report: dict, related_edges: list[dict], edge_ids: list[str]
) -> dict:
    """Stable geometric facts for one validated machine.

    Only facts that must remain identical on site are included: the chosen
    affine matrix, the projected footprint polygon, and for each retained
    edge the seam coverage clips plus this machine's projected star
    coordinates and the exact distance/threshold comparison.  Unrelated
    edges and machines are intentionally excluded so that corrections
    elsewhere cannot move the fingerprint.
    """
    edge_facts = {}
    machine_id = machine_report["machine_id"]
    for eid in edge_ids:
        edge = next(e for e in related_edges if e["edge_id"] == eid)
        coverage = edge["seam_coverage"]
        # Keep only this machine's own clip of the seam; the counterpart
        # machine's clip is irrelevant to its on-site evidence and would
        # make the fingerprint sensitive to unrelated corrections.
        own_clip_key = (
            "covered_by_machine_a"
            if edge["machines"][0] == machine_id
            else "covered_by_machine_b"
        )
        own_stars = [
            obs
            for obs in edge["star_observations"]
            if obs["machine_id"] == machine_id
        ]
        edge_facts[eid] = {
            "seam_id": edge["seam_id"],
            "own_covered_segment": coverage[own_clip_key],
            "this_machine_stars": own_stars,
            "star_comparisons": sorted(
                (obs["star_id"], obs["distance_squared"],
                 obs["threshold"], obs["passes"])
                for obs in own_stars
            ),
        }
    return {
        "machine_id": machine_report["machine_id"],
        "candidate_id": machine_report["candidate_id"],
        "matrix": machine_report["matrix"],
        "projected_footprint": machine_report["projected_footprint"],
        "edges": edge_facts,
    }


def _validation_body(record: ValidationRecord, version: int) -> dict:
    return {
        "machine_id": record.machine_id,
        "candidate_id": record.candidate_id,
        "validated_at_version": record.version,
        "current_version": version,
        "evidence_fingerprint": record.evidence_fingerprint,
        "edge_ids": record.edge_ids,
        "edges_evidence": record.edges_evidence,
    }


def list_validations(session: Session) -> dict:
    with session.lock:
        snapshot = session.current
        return {
            "version": snapshot.version,
            "validations": [
                _validation_body(r, snapshot.version)
                for r in sorted(snapshot.validations.values(),
                                key=lambda r: r.machine_id)
            ],
        }


def correct_session(
    session: Session, patch: dict, expected_version: str | None
) -> dict:
    """Apply a correction while preserving validated machines.

    Returns a body describing the new snapshot on success.  On conflict the
    state is untouched and an ApiError with ``required_releases`` is raised.
    """
    with session.lock:
        check_version(session, expected_version)
        snapshot = session.current
        try:
            new_problem = apply_patch(snapshot.problem, patch)
        except RationalError as exc:
            raise ApiError(400, "invalid_patch", str(exc))

        validated = dict(snapshot.validations)
        forced = {mid: rec.candidate_id for mid, rec in validated.items()}

        # Fast failure: validated candidate removed from the candidate list.
        missing = [
            mid for mid, cid in forced.items()
            if cid not in [c.candidate_id
                           for c in new_problem.machines.get(mid, []).candidates]
            if mid in new_problem.machines
        ]
        missing += [mid for mid in forced if mid not in new_problem.machines]

        result: SolverResult
        if missing:
            result = SolverResult(
                feasible=False,
                conflicts=[
                    {
                        "category": "forced_candidate_missing",
                        "machine_id": mid,
                        "candidate_id": forced[mid],
                    }
                    for mid in sorted(set(missing))
                ],
                conflict_categories=["forced_candidate_missing"],
            )
        else:
            result = solve(new_problem, forced_assignment=forced)

        if result.feasible:
            return _commit_correction(session, snapshot, new_problem, result,
                                      patch, validated)

        # Determine an inclusion-minimal set of validations to release.
        required = _minimal_release_set(
            new_problem, sorted(validated), validated, patch
        )
        raise ApiError(
            409,
            "validations_block_correction",
            "the correction cannot preserve every validated machine; "
            "release the listed validations and resubmit the same correction",
            {
                "current_version": snapshot.version,
                "conflict_categories": result.conflict_categories,
                "required_releases": required,
                "retry_hint": (
                    "POST /sessions/{id}/releases for each machine, then resend "
                    "the identical correction; stored history is unchanged"
                ),
            },
        )


def _commit_correction(
    session: Session,
    previous: Snapshot,
    new_problem: Problem,
    result: SolverResult,
    patch: dict,
    validated: dict[str, ValidationRecord],
) -> dict:
    prepared = PreparedProblem(new_problem)
    report = (
        build_report(new_problem, result.assignment, prepared)
        if result.feasible
        else None
    )
    new_snapshot = Snapshot(
        version=previous.version + 1,
        problem=new_problem,
        result=result,
        report=report,
        prepared=prepared,
        validations=dict(validated),
        published=False,
        note=f"correction after v{previous.version}",
    )

    # Invariant: every surviving validation must still point at the same
    # candidate and reproduce the identical geometric evidence on every
    # edge that is still retained.  Optional edges dropped by the solver
    # after a correction cannot break a validation; they are reported back
    # separately as dropped_optional_edges.
    for mid, record in new_snapshot.validations.items():
        assert result.assignment[mid] == record.candidate_id
        report = new_snapshot.report or build_report(
            new_problem, result.assignment, prepared
        )
        retained_ids = set(result.retained_edges)
        surviving_edge_ids = [eid for eid in record.edge_ids
                              if eid in retained_ids]
        if not surviving_edge_ids:
            raise ApiError(
                409, "validation_geometry_drift",
                f"machine {mid}: every validated edge was dropped by the "
                "correction, so the on-site validation cannot be preserved",
            )
        related = [e for e in report["edges"]
                   if mid in e["machines"] and e["edge_id"] in surviving_edge_ids]
        machine_report = next(
            m for m in report["machines"] if m["machine_id"] == mid
        )
        evidence = _machine_evidence(
            machine_report, related, surviving_edge_ids
        )
        stored = {
            "machine_id": record.machine_id,
            "candidate_id": record.candidate_id,
            "matrix": machine_report["matrix"],
            "projected_footprint": machine_report["projected_footprint"],
            "edges": {eid: record.edges_evidence[eid]
                      for eid in surviving_edge_ids},
        }
        if fingerprint(evidence) != fingerprint(stored):
            raise ApiError(
                409, "validation_geometry_drift",
                f"machine {mid}: geometry no longer matches its validated "
                "evidence fingerprint",
            )

    session.snapshots.append(new_snapshot)
    return {
        "version": new_snapshot.version,
        "feasible": True,
        "assignment": result.assignment,
        "retained_edges": result.retained_edges,
        "dropped_optional_edges": result.dropped_optional_edges,
        "optional_weight": result.optional_weight,
        "changed_machines_vs_previous": result.changed_machines,
        "validated_machines_preserved": sorted(validated),
        "published": False,
    }


def _minimal_release_set(
    problem: Problem,
    validated_ids: list[str],
    validated: dict[str, ValidationRecord],
    patch: dict | None = None,
) -> list[dict]:
    """Inclusion-minimal set of validations that must be released.

    Machines touched by the correction (their candidates, footprint or any
    edge/seam/zone they depend on) are considered first, so machines that
    are merely caught up in machine-id ordering are never needlessly
    released.
    """

    def feasible_with(kept: list[str]) -> bool:
        forced = {mid: validated[mid].candidate_id for mid in kept}
        return solve(problem, forced_assignment=forced).feasible

    if feasible_with(validated_ids):
        return []

    touched = _patch_touched_machines(patch or {}, problem, validated_ids)
    # A validated machine is a true blocker only if releasing it alone
    # (while keeping every other validation) restores feasibility.  This
    # keeps globally-scoped changes such as zone edits from needlessly
    # implicating unrelated machines.
    blockers = [
        mid
        for mid in validated_ids
        if feasible_with([m for m in validated_ids if m != mid])
    ]
    if blockers:
        ordered = blockers
    else:
        ordered = sorted(
            validated_ids,
            key=lambda mid: (0 if mid in touched else 1, mid),
        )
    removed: list[str] = []
    kept = list(validated_ids)
    # Phase 1: remove machines one at a time until feasibility returns.
    for mid in ordered:
        if feasible_with(kept):
            break
        kept = [m for m in kept if m != mid]
        removed.append(mid)
    # Phase 2: try to restore each removal (keeps the result inclusion-minimal).
    for mid in list(removed):
        trial = kept + [mid]
        if feasible_with(trial):
            kept = trial
            removed.remove(mid)
    return [
        {
            "machine_id": mid,
            "candidate_id": validated[mid].candidate_id,
            "validated_at_version": validated[mid].version,
            "reason": "releasing this validation is required to restore a "
                      "feasible hard-constraint assignment after the correction",
        }
        for mid in removed
    ]


def _patch_touched_machines(
    patch: dict, problem: Problem, validated_ids: list[str]
) -> set[str]:
    """Best-effort set of validated machines whose geometry a patch touches."""
    touched: set[str] = set()
    for raw in patch.get("update_machines", []) + patch.get("remove_machines", []):
        mid = raw["machine_id"] if isinstance(raw, dict) else raw
        if mid in validated_ids:
            touched.add(str(mid))
    for raw in patch.get("add_machines", []):
        if str(raw.get("machine_id")) in validated_ids:
            touched.add(str(raw["machine_id"]))
    affected_seams = {
        str(x["seam_id"]) if isinstance(x, dict) else str(x)
        for x in patch.get("update_seams", []) + patch.get("remove_seams", [])
    }
    affected_edges = {
        str(x["edge_id"]) if isinstance(x, dict) else str(x)
        for x in patch.get("update_edges", []) + patch.get("remove_edges", [])
    }
    for raw in patch.get("add_edges", []):
        affected_edges.add(str(raw["edge_id"]))
    for edge in problem.edges.values():
        if edge.edge_id in affected_edges or edge.seam_id in affected_seams:
            for mid in (edge.machine_a, edge.machine_b):
                if mid in validated_ids:
                    touched.add(mid)
    # Zone changes can affect every machine, so mark all validated machines.
    if patch.get("update_zones") or patch.get("add_zones") or patch.get("remove_zones"):
        touched.update(validated_ids)
    return touched


def published_body(session: Session) -> dict:
    with session.lock:
        snapshot = session.current
        if not snapshot.published:
            raise ApiError(409, "not_published",
                           "this session has no confirmed published layout")
        result = snapshot.result
        return {
            "session_id": session.session_id,
            "version": snapshot.version,
            "published": True,
            "assignment": result.assignment,
            "candidate_id_tuple": result.candidate_id_tuple,
            "retained_edges": result.retained_edges,
            "dropped_optional_edges": result.dropped_optional_edges,
            "optional_weight": result.optional_weight,
            "layout_fingerprint": fingerprint(
                {"assignment": result.assignment,
                 "retained_edges": result.retained_edges}
            ),
            "validated_machines": sorted(snapshot.validations),
        }


def history_body(session: Session) -> dict:
    with session.lock:
        return {
            "session_id": session.session_id,
            "history": [
                {
                    "version": s.version,
                    "published": s.published,
                    "feasible": s.result.feasible,
                    "assignment": s.result.assignment,
                    "validated_machines": sorted(s.validations),
                    "note": s.note,
                }
                for s in session.snapshots
            ],
        }


def verify_body(session: Session) -> dict:
    with session.lock:
        snapshot = session.current
        if not snapshot.result.feasible:
            raise ApiError(422, "no_feasible_layout",
                           "infeasible layout has no verification report",
                           {"conflict_categories": snapshot.result.conflict_categories})
        report = snapshot.report or build_report(
            snapshot.problem, snapshot.result.assignment, snapshot.prepared
        )
        return {
            "session_id": session.session_id,
            "version": snapshot.version,
            "layout_fingerprint": fingerprint(
                {"assignment": snapshot.result.assignment,
                 "retained_edges": snapshot.result.retained_edges}
            ),
            "arithmetic": "exact rational (fractions.Fraction); no floating point",
            "report": report,
        }
