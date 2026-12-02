"""Reproducible rational verification reports for a concrete assignment."""
from __future__ import annotations

from .model import Problem
from .rational import str_fraction
from .solver import EdgeEvaluation, PreparedProblem, fr


def _pts(points) -> list[list[str]]:
    return [[str_fraction(x), str_fraction(y)] for x, y in points]


def build_report(
    problem: Problem,
    assignment: dict[str, str],
    prepared: PreparedProblem | None = None,
) -> dict:
    """Assemble the full on-site verification evidence for an assignment."""
    prepared = prepared or PreparedProblem(problem)
    order = prepared.order

    machines_report = []
    for mid in order:
        cid = assignment[mid]
        poly = prepared.footprints[mid][cid]
        zone_hits = prepared.zone_hits[mid][cid]
        matrix = next(
            c.matrix for c in problem.machines[mid].candidates
            if c.candidate_id == cid
        )
        machines_report.append(
            {
                "machine_id": mid,
                "candidate_id": cid,
                "matrix": {k: str_fraction(v) for k, v in matrix.items()},
                "projected_footprint": _pts(poly.vertices),
                "forbidden_zone_intersections": zone_hits,
                "passes_forbidden_zones": not zone_hits,
            }
        )

    edges_report = []
    retained, dropped, hard_ok = [], [], True
    for edge in sorted(problem.edges.values(), key=lambda e: e.edge_id):
        ev: EdgeEvaluation = prepared.edge_evaluation(edge, assignment)
        edges_report.append(_edge_report(edge, ev))
        if ev.passes:
            retained.append(edge.edge_id)
        else:
            if edge.required:
                hard_ok = False
            else:
                dropped.append(edge.edge_id)

    seams_report = []
    for seam in sorted(problem.seams.values(), key=lambda s: s.seam_id):
        related_edges = [
            e for e in problem.edges.values() if e.seam_id == seam.seam_id
        ]
        related_machines = sorted(
            {mid for e in related_edges for mid in (e.machine_a, e.machine_b)}
        )
        footprints = []
        coverage_clips = []
        segment = (seam.start, seam.end)
        for mid in related_machines:
            cid = assignment[mid]
            poly = prepared.footprints[mid][cid]
            footprints.append(
                {
                    "machine_id": mid,
                    "candidate_id": cid,
                    "polygon": _pts(poly.vertices),
                }
            )
            clip = poly.clip_segment(segment)
            coverage_clips.append(
                {
                    "machine_id": mid,
                    "covered_segment": None
                    if clip is None
                    else {
                        "start": _pts([clip[0]])[0],
                        "end": _pts([clip[1]])[0],
                    },
                    "covers_full_closed_segment": clip == segment,
                }
            )
        seams_report.append(
            {
                "seam_id": seam.seam_id,
                "required_closed_segment": {
                    "start": _pts([seam.start])[0],
                    "end": _pts([seam.end])[0],
                },
                "machines": footprints,
                "coverage": coverage_clips,
                "referencing_edges": sorted(e.edge_id for e in related_edges),
            }
        )

    zones_report = [
        {
            "zone_id": zid,
            "polygon": _pts(zone.polygon),
        }
        for zid, zone in sorted(problem.zones.items())
    ]

    return {
        "hard_constraints_satisfied": hard_ok,
        "machines": machines_report,
        "seams": seams_report,
        "forbidden_zones": zones_report,
        "edges": edges_report,
        "retained_edges": sorted(retained),
        "dropped_optional_edges": sorted(dropped),
    }


def _edge_report(edge, ev: EdgeEvaluation) -> dict:
    return {
        "edge_id": edge.edge_id,
        "required": edge.required,
        "weight": edge.weight,
        "machines": [edge.machine_a, edge.machine_b],
        "seam_id": edge.seam_id,
        "passes": ev.passes,
        "seam_coverage": _jsonable_coverage(ev.seam_coverage),
        "star_observations": [
            {
                "star_id": s["star_id"],
                "machine_id": s["machine_a"],
                "projected_coordinate": [
                    str_fraction(s["projected_a"][0]),
                    str_fraction(s["projected_a"][1]),
                ],
                "distance_squared": fr(s["distance_squared"]),
                "threshold": fr(s["threshold"]),
                "passes": s["passes"],
            }
            for s in ev.star_results
        ]
        + [
            {
                "star_id": s["star_id"],
                "machine_id": s["machine_b"],
                "projected_coordinate": [
                    str_fraction(s["projected_b"][0]),
                    str_fraction(s["projected_b"][1]),
                ],
                "distance_squared": fr(s["distance_squared"]),
                "threshold": fr(s["threshold"]),
                "passes": s["passes"],
            }
            for s in ev.star_results
        ],
        "star_observations_by_machine": {
            edge.machine_a: [
                {
                    "star_id": s["star_id"],
                    "projected_coordinate": [
                        str_fraction(s["projected_a"][0]),
                        str_fraction(s["projected_a"][1]),
                    ],
                }
                for s in ev.star_results
            ],
            edge.machine_b: [
                {
                    "star_id": s["star_id"],
                    "projected_coordinate": [
                        str_fraction(s["projected_b"][0]),
                        str_fraction(s["projected_b"][1]),
                    ],
                }
                for s in ev.star_results
            ],
        },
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


def _jsonable_coverage(coverage: dict | None) -> dict | None:
    if coverage is None:
        return None

    def seg(seg_value):
        if seg_value is None:
            return None
        return {
            "start": [str_fraction(seg_value["start"][0]),
                      str_fraction(seg_value["start"][1])],
            "end": [str_fraction(seg_value["end"][0]),
                    str_fraction(seg_value["end"][1])],
        }

    return {
        "seam_id": coverage["seam_id"],
        "required_segment": seg(coverage["required_segment"]),
        "covered_by_machine_a": seg(coverage["covered_by_machine_a"]),
        "covered_by_machine_b": seg(coverage["covered_by_machine_b"]),
        "fully_covered_by_both": coverage["fully_covered_by_both"],
    }
