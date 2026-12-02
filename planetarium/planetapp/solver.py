"""Exact branch-and-bound solver for projector stitching.

Objective order (lexicographic):
  1. every hard constraint must hold (locked candidates, forbidden zones,
     seam coverage and star-distance thresholds on required edges);
  2. maximize the total weight of retained optional edges;
  3. minimize the number of machines whose chosen candidate differs from
     the previous assignment;
  4. minimize the tuple of chosen candidate ids ordered by machine number.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from .geometry import (
    ConvexPolygon,
    squared_distance,
    transform_point,
    transform_polygon,
)
from .model import Edge, Problem


@dataclass
class Violation:
    kind: str  # 'zone' | 'seam_coverage' | 'star_distance'
    detail: str
    edge_id: str | None = None
    seam_id: str | None = None
    zone_id: str | None = None
    star_id: str | None = None
    limit: str | None = None
    actual: str | None = None


@dataclass
class EdgeEvaluation:
    edge_id: str
    required: bool
    passes: bool
    violations: list[Violation]
    star_results: list[dict] = field(default_factory=list)
    seam_coverage: dict | None = None


@dataclass
class SolverResult:
    feasible: bool
    assignment: dict[str, str] | None = None
    retained_edges: list[str] = field(default_factory=list)
    dropped_optional_edges: list[str] = field(default_factory=list)
    optional_weight: int = 0
    changed_machines: int = 0
    candidate_id_tuple: list[str] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    conflict_categories: list[str] = field(default_factory=list)


def fr(value: Fraction) -> str:
    """Exact fraction string: integers stay integers, otherwise p/q."""
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


class PreparedProblem:
    """Cache of every geometry fact that depends only on one candidate."""

    def __init__(self, problem: Problem):
        self.problem = problem
        self.order = sorted(problem.machines)
        self.footprints: dict[str, dict[str, ConvexPolygon]] = {}
        self.zone_hits: dict[str, dict[str, list[str]]] = {}
        self.star_projections: dict[tuple[str, str], dict[str, Point]] = {}
        self._prepare()

    def _prepare(self) -> None:
        problem = self.problem
        zone_polys = {
            zid: ConvexPolygon(z.polygon, f"zone {zid}")
            for zid, z in problem.zones.items()
        }
        for mid, machine in problem.machines.items():
            self.footprints[mid] = {}
            self.zone_hits[mid] = {}
            for cand in machine.candidates:
                poly = ConvexPolygon(
                    transform_polygon(cand.matrix, machine.footprint_local),
                    f"machine {mid} candidate {cand.candidate_id} footprint",
                )
                self.footprints[mid][cand.candidate_id] = poly
                self.zone_hits[mid][cand.candidate_id] = [
                    zid
                    for zid, zpoly in zone_polys.items()
                    if poly.intersects_interior_of(zpoly)
                ]
                projections: dict[str, Point] = {}
                for edge in problem.edges.values():
                    if mid not in (edge.machine_a, edge.machine_b):
                        continue
                    for pair in edge.pairs:
                        local = pair.p if mid == edge.machine_a else pair.q
                        projections[f"{edge.edge_id}:{pair.star_id}"] = (
                            transform_point(cand.matrix, local)
                        )
                self.star_projections[(mid, cand.candidate_id)] = projections

    def candidate_domain(self, mid: str) -> list[str]:
        machine = self.problem.machines[mid]
        ids = sorted(c.candidate_id for c in machine.candidates)
        if machine.locked:
            return [machine.locked_candidate_id]  # type: ignore[list-item]
        return ids

    def zone_violations(self, mid: str, cid: str) -> list[Violation]:
        return [
            Violation(
                kind="zone",
                detail=(
                    f"machine {mid} candidate {cid} footprint intersects the "
                    f"interior of forbidden zone {zid}"
                ),
                zone_id=zid,
            )
            for zid in self.zone_hits[mid][cid]
        ]

    def edge_evaluation(
        self, edge: Edge, assignment: dict[str, str]
    ) -> EdgeEvaluation:
        """Evaluate one edge given candidates for both endpoint machines."""
        a, b = edge.machine_a, edge.machine_b
        if a not in assignment or b not in assignment:
            raise KeyError("edge endpoints must both be assigned")
        cid_a, cid_b = assignment[a], assignment[b]
        poly_a = self.footprints[a][cid_a]
        poly_b = self.footprints[b][cid_b]
        seam = self.problem.seams[edge.seam_id]
        segment = (seam.start, seam.end)
        violations: list[Violation] = []

        clip_a = poly_a.clip_segment(segment)
        clip_b = poly_b.clip_segment(segment)
        if clip_a is None:
            violations.append(
                Violation(
                    kind="seam_coverage",
                    detail=(
                        f"machine {a} candidate {cid_a} covers no point of "
                        f"seam {seam.seam_id}"
                    ),
                    edge_id=edge.edge_id,
                    seam_id=seam.seam_id,
                )
            )
        if clip_b is None:
            violations.append(
                Violation(
                    kind="seam_coverage",
                    detail=(
                        f"machine {b} candidate {cid_b} covers no point of "
                        f"seam {seam.seam_id}"
                    ),
                    edge_id=edge.edge_id,
                    seam_id=seam.seam_id,
                )
            )
        gap_a = clip_a is not None and clip_a != segment
        gap_b = clip_b is not None and clip_b != segment
        if gap_a or gap_b:
            violations.append(
                Violation(
                    kind="seam_coverage",
                    detail=(
                        f"seam {seam.seam_id} is not fully covered by both "
                        f"footprints (a={a}:{cid_a}, b={b}:{cid_b})"
                    ),
                    edge_id=edge.edge_id,
                    seam_id=seam.seam_id,
                )
            )
        coverage = {
            "seam_id": seam.seam_id,
            "required_segment": {
                "start": [seam.start[0], seam.start[1]],
                "end": [seam.end[0], seam.end[1]],
            },
            "covered_by_machine_a": _seg(clip_a) if clip_a else None,
            "covered_by_machine_b": _seg(clip_b) if clip_b else None,
            "fully_covered_by_both": not (gap_a or gap_b)
            and clip_a is not None
            and clip_b is not None,
        }

        star_results = []
        proj_a = self.star_projections[(a, cid_a)]
        proj_b = self.star_projections[(b, cid_b)]
        for pair in edge.pairs:
            key = f"{edge.edge_id}:{pair.star_id}"
            pa, pb = proj_a[key], proj_b[key]
            dist2 = squared_distance(pa, pb)
            limit = edge.threshold if pair.threshold is None else pair.threshold
            ok = dist2 <= limit
            star_results.append(
                {
                    "star_id": pair.star_id,
                    "machine_a": a,
                    "machine_b": b,
                    "projected_a": [pa[0], pa[1]],
                    "projected_b": [pb[0], pb[1]],
                    "distance_squared": dist2,
                    "threshold": limit,
                    "passes": ok,
                }
            )
            if not ok:
                violations.append(
                    Violation(
                        kind="star_distance",
                        detail=(
                            f"edge {edge.edge_id} star {pair.star_id}: squared "
                            f"distance {fr(dist2)} exceeds threshold {fr(limit)}"
                        ),
                        edge_id=edge.edge_id,
                        seam_id=seam.seam_id,
                        star_id=pair.star_id,
                        limit=fr(limit),
                        actual=fr(dist2),
                    )
                )
        return EdgeEvaluation(
            edge_id=edge.edge_id,
            required=edge.required,
            passes=not violations,
            violations=violations,
            star_results=star_results,
            seam_coverage=coverage,
        )


def _seg(seg: tuple | None) -> dict | None:
    if seg is None:
        return None
    s, e = seg
    return {"start": [s[0], s[1]], "end": [e[0], e[1]]}


def solve(
    problem: Problem,
    forced_assignment: dict[str, str] | None = None,
) -> SolverResult:
    """Find the lexicographically optimal assignment.

    ``forced_assignment`` additionally pins machines (used for validated
    machines that must keep their on-site verified results).
    """
    prepared = PreparedProblem(problem)
    forced = dict(forced_assignment or {})
    for mid, cid in forced.items():
        if mid not in problem.machines:
            raise ValueError(f"forced assignment references unknown machine {mid!r}")
        available = [c.candidate_id for c in problem.machines[mid].candidates]
        if cid not in available:
            return SolverResult(
                feasible=False,
                conflicts=[
                    {
                        "category": "forced_candidate_missing",
                        "machine_id": mid,
                        "candidate_id": cid,
                        "detail": (
                            f"machine {mid} is forced to candidate {cid!r}, which "
                            "no longer exists after the correction"
                        ),
                    }
                ],
                conflict_categories=["forced_candidate_missing"],
            )

    domains: dict[str, list[str]] = {}
    for mid in prepared.order:
        machine = problem.machines[mid]
        domain = prepared.candidate_domain(mid)
        if mid in forced:
            if forced[mid] not in domain:
                return SolverResult(
                    feasible=False,
                    conflicts=[
                        {
                            "category": "locked_conflict",
                            "machine_id": mid,
                            "detail": (
                                f"machine {mid} is locked to "
                                f"{machine.locked_candidate_id!r} but forced to "
                                f"{forced[mid]!r}"
                            ),
                        }
                    ],
                    conflict_categories=["locked_conflict"],
                )
            domain = [forced[mid]]
        domains[mid] = domain

    edges_by_latest: dict[str, list[Edge]] = {mid: [] for mid in prepared.order}
    for edge in problem.edges.values():
        later = max(edge.machine_a, edge.machine_b, key=prepared.order.index)
        edges_by_latest[later].append(edge)

    best: dict[str, Any] | None = None
    assignment: dict[str, str] = {}

    def evaluate_complete() -> None:
        nonlocal best
        retained_weight = 0
        retained, dropped = [], []
        for edge in problem.edges.values():
            ev = prepared.edge_evaluation(edge, assignment)
            if ev.passes:
                retained.append(edge.edge_id)
                if not edge.required:
                    retained_weight += edge.weight
            elif not edge.required:
                dropped.append(edge.edge_id)
            else:
                return  # required edge failure: infeasible leaf
        changed = _changed_count(problem, assignment)
        cid_tuple = tuple(assignment[m] for m in prepared.order)
        score = (-retained_weight, changed, cid_tuple)
        current = {
            "assignment": dict(assignment),
            "weight": retained_weight,
            "retained": sorted(retained),
            "dropped": sorted(dropped),
            "score": score,
        }
        if best is None or score < best["score"]:
            best = current

    def backtrack(index: int) -> None:
        if index == len(prepared.order):
            evaluate_complete()
            return
        mid = prepared.order[index]
        pending_edges = edges_by_latest[mid]
        for cid in domains[mid]:
            if prepared.zone_violations(mid, cid):
                continue
            assignment[mid] = cid
            ok = True
            for edge in pending_edges:
                if edge.required:
                    ev = prepared.edge_evaluation(edge, assignment)
                    if not ev.passes:
                        ok = False
                        break
            if ok:
                backtrack(index + 1)
            del assignment[mid]

    backtrack(0)

    if best is None:
        conflicts, categories = diagnose(problem, prepared, forced)
        return SolverResult(
            feasible=False,
            conflicts=conflicts,
            conflict_categories=categories,
        )

    final_assignment = best["assignment"]
    return SolverResult(
        feasible=True,
        assignment=final_assignment,
        retained_edges=best["retained"],
        dropped_optional_edges=best["dropped"],
        optional_weight=best["weight"],
        changed_machines=_changed_count(problem, final_assignment),
        candidate_id_tuple=[final_assignment[m] for m in prepared.order],
    )


def _changed_count(problem: Problem, assignment: dict[str, str]) -> int:
    if problem.previous is None:
        return 0
    return sum(
        1 for mid, cid in assignment.items() if problem.previous.get(mid) != cid
    )


# ---------------------------------------------------------------------------
# Infeasibility diagnostics
# ---------------------------------------------------------------------------


def diagnose(
    problem: Problem,
    prepared: PreparedProblem,
    forced: dict[str, str],
) -> tuple[list[dict], list[str]]:
    """Enumerate hard-constraint conflict categories when no assignment works."""
    conflicts: list[dict] = []
    categories: set[str] = set()

    for mid in prepared.order:
        machine = problem.machines[mid]
        effective_cid: str | None = None
        if mid in forced:
            effective_cid = forced[mid]
        elif machine.locked:
            effective_cid = machine.locked_candidate_id  # type: ignore[assignment]
        if effective_cid is not None:
            hits = prepared.zone_hits[mid][effective_cid]
            if hits:
                categories.add("forbidden_zone_intersection")
                conflicts.append(
                    {
                        "category": "forbidden_zone_intersection",
                        "machine_id": mid,
                        "candidate_id": effective_cid,
                        "zones": hits,
                        "detail": (
                            f"fixed machine {mid} candidate {effective_cid} "
                            f"enters forbidden zone interior: {hits}"
                        ),
                    }
                )
            continue
        viable = [
            c.candidate_id
            for c in machine.candidates
            if not prepared.zone_hits[mid][c.candidate_id]
        ]
        if not viable:
            categories.add("forbidden_zone_intersection")
            conflicts.append(
                {
                    "category": "forbidden_zone_intersection",
                    "machine_id": mid,
                    "detail": (
                        f"every candidate of machine {mid} intersects a forbidden "
                        "zone interior"
                    ),
                }
            )

    for edge in problem.edges.values():
        if not edge.required:
            continue
        a, b = edge.machine_a, edge.machine_b
        any_pair_ok = False
        # All evaluated pairs kept here so classification is not skewed by
        # the two-sample reporting cap.
        all_failures: list[dict] = []
        for ca in problem.machines[a].candidates:
            for cb in problem.machines[b].candidates:
                ev = prepared.edge_evaluation(
                    edge, {a: ca.candidate_id, b: cb.candidate_id}
                )
                if ev.passes:
                    any_pair_ok = True
                    break
                all_failures.append(
                    {
                        "candidate_a": ca.candidate_id,
                        "candidate_b": cb.candidate_id,
                        "kinds": sorted({v.kind for v in ev.violations}),
                        "violations": [
                            {
                                "kind": v.kind,
                                "detail": v.detail,
                                "star_id": v.star_id,
                                "limit": v.limit,
                                "actual": v.actual,
                            }
                            for v in ev.violations
                        ],
                    }
                )
            if any_pair_ok:
                break
        if not any_pair_ok:
            # A kind is a standalone cause if at least one candidate pair
            # fails on that kind alone; otherwise it only appears in mixed
            # failures and is reported under the generic combined category.
            standalone_kinds = {
                kind
                for failure in all_failures
                if len(failure["kinds"]) == 1
                for kind in failure["kinds"]
            }
            mapping = {
                "star_distance": "star_distance_threshold",
                "seam_coverage": "seam_coverage",
                "zone": "forbidden_zone_intersection",
            }
            for kind in sorted(standalone_kinds):
                category = mapping.get(kind, "required_edge_unsatisfiable")
                categories.add(category)
                records = [
                    f for f in all_failures if kind in f["kinds"]
                ][:2]
                conflicts.append(
                    {
                        "category": category,
                        "edge_id": edge.edge_id,
                        "seam_id": edge.seam_id,
                        "machines": [a, b],
                        "detail": (
                            f"no candidate pair for required edge "
                            f"{edge.edge_id} satisfies the {kind} constraint"
                        ),
                        "sample_failures": records,
                    }
                )
            other = [f for f in all_failures if len(f["kinds"]) > 1]
            if not standalone_kinds and other:
                categories.add("required_edge_unsatisfiable")
                conflicts.append(
                    {
                        "category": "required_edge_unsatisfiable",
                        "edge_id": edge.edge_id,
                        "seam_id": edge.seam_id,
                        "machines": [a, b],
                        "detail": (
                            f"required edge {edge.edge_id} fails only through "
                            "combined constraint violations"
                        ),
                        "sample_failures": other[:2],
                    }
                )

    if not conflicts:
        categories.add("combined_overconstraint")
        conflicts.append(
            {
                "category": "combined_overconstraint",
                "detail": (
                    "each machine has locally viable candidates but no "
                    "combination satisfies every hard constraint together"
                ),
            }
        )
    return conflicts, sorted(categories)
