"""Problem model: parsing, validation and correction patches.

All fields are parsed into exact :class:`fractions.Fraction` values at the
boundary.  Input JSON must not contain floating-point literals.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from .geometry import ConvexPolygon, Point
from .rational import RationalError, frac, frac_field, parse_json, point


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    matrix: dict  # a,b,c,d,e,f as Fractions


@dataclass
class Machine:
    machine_id: str
    footprint_local: list[Point]
    candidates: list[Candidate]
    locked: bool
    locked_candidate_id: str | None


@dataclass
class StarPair:
    star_id: str
    p: Point  # local point observed by machine A
    q: Point  # local point observed by machine B
    threshold: Fraction | None  # per-pair override of edge threshold


@dataclass
class Edge:
    edge_id: str
    machine_a: str
    machine_b: str
    seam_id: str
    pairs: list[StarPair]
    threshold: Fraction
    required: bool
    weight: int


@dataclass
class Seam:
    seam_id: str
    start: Point
    end: Point


@dataclass
class ForbiddenZone:
    zone_id: str
    polygon: list[Point]


@dataclass
class Problem:
    machines: dict[str, Machine]
    seams: dict[str, Seam]
    zones: dict[str, ForbiddenZone]
    edges: dict[str, Edge]
    previous: dict[str, str] | None = None
    source: dict[str, Any] = field(default_factory=dict)

    def machine_order(self) -> list[str]:
        return sorted(self.machines)


def _candidate(raw: dict) -> Candidate:
    for key in ("candidate_id", "a", "b", "c", "d", "e", "f"):
        if key not in raw:
            raise RationalError(f"candidate missing field {key!r}")
    matrix = {k: frac_field(raw, k) for k in ("a", "b", "c", "d", "e", "f")}
    return Candidate(candidate_id=str(raw["candidate_id"]), matrix=matrix)


def _machine(raw: dict) -> Machine:
    mid = str(raw["machine_id"])
    footprint = [point(p) for p in raw["footprint_local"]]
    # Convexity is validated at construction time.
    ConvexPolygon(footprint, f"machine {mid} footprint")
    if "candidates" not in raw or not raw["candidates"]:
        raise RationalError(f"machine {mid}: at least one candidate is required")
    candidates = [_candidate(c) for c in raw["candidates"]]
    ids = [c.candidate_id for c in candidates]
    if len(set(ids)) != len(ids):
        raise RationalError(f"machine {mid}: duplicate candidate ids")
    locked = bool(raw.get("locked", False))
    locked_id = raw.get("locked_candidate_id")
    if locked:
        if locked_id is None:
            raise RationalError(f"machine {mid}: locked machine needs locked_candidate_id")
        locked_id = str(locked_id)
        if locked_id not in ids:
            raise RationalError(
                f"machine {mid}: locked candidate {locked_id!r} is not among candidates"
            )
    return Machine(mid, footprint, candidates, locked, locked_id)


def _edge(raw: dict) -> Edge:
    eid = str(raw["edge_id"])
    seam_id = str(raw["seam_id"])
    a, b = str(raw["machine_a"]), str(raw["machine_b"])
    if a == b:
        raise RationalError(f"edge {eid}: machine_a and machine_b must differ")
    threshold = frac_field(raw, "threshold")
    if threshold < 0:
        raise RationalError(f"edge {eid}: threshold must be non-negative")
    pairs = []
    for pr in raw.get("star_pairs", []):
        pair_threshold = frac(pr["threshold"]) if "threshold" in pr else None
        if pair_threshold is not None and pair_threshold < 0:
            raise RationalError(f"edge {eid}: star threshold must be non-negative")
        pairs.append(
            StarPair(
                star_id=str(pr["star_id"]),
                p=point(pr["p"]),
                q=point(pr["q"]),
                threshold=pair_threshold,
            )
        )
    weight = int(raw.get("weight", 1))
    if weight < 0:
        raise RationalError(f"edge {eid}: weight must be non-negative")
    return Edge(
        edge_id=eid,
        machine_a=a,
        machine_b=b,
        seam_id=seam_id,
        pairs=pairs,
        threshold=threshold,
        required=bool(raw.get("required", True)),
        weight=weight,
    )


def _seam(raw: dict) -> Seam:
    sid = str(raw["seam_id"])
    start, end = point(raw["start"]), point(raw["end"])
    if start == end:
        raise RationalError(f"seam {sid}: start and end must differ")
    return Seam(sid, start, end)


def _zone(raw: dict) -> ForbiddenZone:
    zid = str(raw["zone_id"])
    poly = [point(p) for p in raw["polygon"]]
    ConvexPolygon(poly, f"forbidden zone {zid}")
    return ForbiddenZone(zid, poly)


def parse_problem(raw: dict) -> Problem:
    if not isinstance(raw, dict):
        raise RationalError("problem payload must be a JSON object")
    machines = {m.machine_id: m for m in (_machine(x) for x in raw.get("machines", []))}
    if not machines:
        raise RationalError("at least one machine is required")
    seams = {s.seam_id: s for s in (_seam(x) for x in raw.get("seams", []))}
    zones = {z.zone_id: z for z in (_zone(x) for x in raw.get("forbidden_zones", []))}
    edges = {e.edge_id: e for e in (_edge(x) for x in raw.get("edges", []))}

    for eid, edge in edges.items():
        if edge.machine_a not in machines or edge.machine_b not in machines:
            raise RationalError(f"edge {eid}: unknown machine reference")
        if edge.seam_id not in seams:
            raise RationalError(f"edge {eid}: unknown seam {edge.seam_id!r}")
        star_ids = [p.star_id for p in edge.pairs]
        if len(set(star_ids)) != len(star_ids):
            raise RationalError(f"edge {eid}: duplicate star ids")
    previous = raw.get("previous_assignment")
    if previous is not None:
        if not isinstance(previous, dict):
            raise RationalError("previous_assignment must map machine_id -> candidate_id")
        previous = {str(k): str(v) for k, v in previous.items()}
        for mid, cid in previous.items():
            if mid not in machines:
                raise RationalError(f"previous_assignment: unknown machine {mid!r}")
            if cid not in [c.candidate_id for c in machines[mid].candidates]:
                raise RationalError(
                    f"previous_assignment: machine {mid} has no candidate {cid!r}"
                )
    return Problem(
        machines=machines,
        seams=seams,
        zones=zones,
        edges=edges,
        previous=previous,
        source=raw,
    )


def parse_problem_text(text: str) -> Problem:
    return parse_problem(parse_json(text))


# ---------------------------------------------------------------------------
# Correction patches
# ---------------------------------------------------------------------------


def _patch_candidates(machine: Machine, update: dict) -> None:
    if "candidates" in update:
        candidates = [_candidate(c) for c in update["candidates"]]
        if not candidates:
            raise RationalError(
                f"machine {machine.machine_id}: candidate list cannot become empty"
            )
        machine.candidates = candidates
    if "locked" in update:
        machine.locked = bool(update["locked"])
    if "locked_candidate_id" in update:
        value = update["locked_candidate_id"]
        machine.locked_candidate_id = None if value is None else str(value)
    if machine.locked:
        ids = [c.candidate_id for c in machine.candidates]
        if machine.locked_candidate_id not in ids:
            raise RationalError(
                f"machine {machine.machine_id}: locked candidate "
                f"{machine.locked_candidate_id!r} not in candidate list"
            )
    elif machine.locked_candidate_id is not None:
        ids = [c.candidate_id for c in machine.candidates]
        if machine.locked_candidate_id not in ids:
            machine.locked_candidate_id = None


def apply_patch(problem: Problem, patch: dict) -> Problem:
    """Return a new Problem with a correction patch applied.

    Supported operations, each keyed by entity id:
      * ``update_machines`` / ``remove_machines`` / ``add_machines``
      * ``update_seams``    / ``remove_seams``    / ``add_seams``
      * ``update_zones``    / ``remove_zones``    / ``add_zones``
      * ``update_edges``    / ``remove_edges``    / ``add_edges``
    Removing a machine/seam cascades to edges that reference it.
    """
    machines = {k: Machine(v.machine_id, list(v.footprint_local),
                           list(v.candidates), v.locked, v.locked_candidate_id)
                for k, v in problem.machines.items()}
    seams = dict(problem.seams)
    zones = dict(problem.zones)
    edges = dict(problem.edges)

    for raw in patch.get("add_machines", []):
        m = _machine(raw)
        if m.machine_id in machines:
            raise RationalError(f"add_machines: {m.machine_id!r} already exists")
        machines[m.machine_id] = m
    for raw in patch.get("update_machines", []):
        mid = str(raw["machine_id"])
        if mid not in machines:
            raise RationalError(f"update_machines: unknown machine {mid!r}")
        if "footprint_local" in raw:
            fp = [point(p) for p in raw["footprint_local"]]
            ConvexPolygon(fp, f"machine {mid} footprint")
            machines[mid].footprint_local = fp
        _patch_candidates(machines[mid], raw)
    for mid in patch.get("remove_machines", []):
        mid = str(mid)
        if mid not in machines:
            raise RationalError(f"remove_machines: unknown machine {mid!r}")
        del machines[mid]
        for eid in [e for e, ed in edges.items()
                    if mid in (ed.machine_a, ed.machine_b)]:
            del edges[eid]

    for raw in patch.get("add_seams", []):
        s = _seam(raw)
        if s.seam_id in seams:
            raise RationalError(f"add_seams: {s.seam_id!r} already exists")
        seams[s.seam_id] = s
    for raw in patch.get("update_seams", []):
        sid = str(raw["seam_id"])
        if sid not in seams:
            raise RationalError(f"update_seams: unknown seam {sid!r}")
        seams[sid] = _seam({**seams[sid].__dict__, **raw, "seam_id": sid})
    for sid in patch.get("remove_seams", []):
        sid = str(sid)
        if sid not in seams:
            raise RationalError(f"remove_seams: unknown seam {sid!r}")
        del seams[sid]
        for eid in [e for e, ed in edges.items() if ed.seam_id == sid]:
            del edges[eid]

    for raw in patch.get("add_zones", []):
        z = _zone(raw)
        if z.zone_id in zones:
            raise RationalError(f"add_zones: {z.zone_id!r} already exists")
        zones[z.zone_id] = z
    for raw in patch.get("update_zones", []):
        zid = str(raw["zone_id"])
        if zid not in zones:
            raise RationalError(f"update_zones: unknown zone {zid!r}")
        zones[zid] = _zone({**zones[zid].__dict__, **raw, "zone_id": zid})
    for zid in patch.get("remove_zones", []):
        zid = str(zid)
        if zid not in zones:
            raise RationalError(f"remove_zones: unknown zone {zid!r}")
        del zones[zid]

    for raw in patch.get("add_edges", []):
        e = _edge(raw)
        if e.edge_id in edges:
            raise RationalError(f"add_edges: {e.edge_id!r} already exists")
        edges[e.edge_id] = e
    for raw in patch.get("update_edges", []):
        eid = str(raw["edge_id"])
        if eid not in edges:
            raise RationalError(f"update_edges: unknown edge {eid!r}")
        merged = {
            "edge_id": eid,
            "machine_a": edges[eid].machine_a,
            "machine_b": edges[eid].machine_b,
            "seam_id": edges[eid].seam_id,
            "threshold": edges[eid].threshold,
            "required": edges[eid].required,
            "weight": edges[eid].weight,
            "star_pairs": [
                {
                    "star_id": p.star_id,
                    "p": [p.p[0], p.p[1]],
                    "q": [p.q[0], p.q[1]],
                    **({"threshold": p.threshold} if p.threshold is not None else {}),
                }
                for p in edges[eid].pairs
            ],
        }
        merged.update(raw)
        merged["edge_id"] = eid
        edges[eid] = _edge(merged)
    for eid in patch.get("remove_edges", []):
        eid = str(eid)
        if eid not in edges:
            raise RationalError(f"remove_edges: unknown edge {eid!r}")
        del edges[eid]

    if not machines:
        raise RationalError("patch would remove every machine")

    # Re-run cross-reference validation on the result.
    rebuilt = Problem(machines=machines, seams=seams, zones=zones, edges=edges,
                      previous=problem.previous, source=problem.source)
    for eid, edge in rebuilt.edges.items():
        if edge.machine_a not in machines or edge.machine_b not in machines:
            raise RationalError(f"edge {eid}: dangling machine reference after patch")
        if edge.seam_id not in seams:
            raise RationalError(f"edge {eid}: dangling seam reference after patch")
    return rebuilt
