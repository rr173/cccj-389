#!/usr/bin/env python3
"""Command line entry points for the planetarium stitching service.

Usage:
  python -m planetapp.cli solve    problem.json [--out report.json]
  python -m planetapp.cli verify   problem.json assignment.json
  python -m planetapp.cli serve    [--host 127.0.0.1] [--port 8080]

Every computation uses fractions.Fraction; floats are rejected on input.
"""
from __future__ import annotations

import argparse
import json
import sys

from .rational import RationalError, parse_json, to_jsonable
from .model import parse_problem
from .server import build_server
from .solver import solve
from .verification import build_report


def _load(path: str):
    with open(path, "r", encoding="utf-8") as handle:
        return parse_json(handle.read())


def _emit(payload, out: str | None) -> None:
    text = json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2)
    if out:
        with open(out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    else:
        print(text)


def cmd_solve(args) -> int:
    raw = _load(args.problem)
    try:
        problem = parse_problem(raw)
    except RationalError as exc:
        print(json.dumps({"error": {"code": "invalid_problem", "message": str(exc)}}))
        return 2
    result = solve(problem)
    if not result.feasible:
        _emit(
            {
                "feasible": False,
                "conflict_categories": result.conflict_categories,
                "conflicts": result.conflicts,
            },
            args.out,
        )
        return 1
    report = build_report(problem, result.assignment)
    _emit(
        {
            "feasible": True,
            "assignment": result.assignment,
            "candidate_id_tuple": result.candidate_id_tuple,
            "retained_edges": result.retained_edges,
            "dropped_optional_edges": result.dropped_optional_edges,
            "optional_weight": result.optional_weight,
            "changed_machines_vs_previous": result.changed_machines,
            "report": report,
        },
        args.out,
    )
    return 0


def cmd_verify(args) -> int:
    problem = parse_problem(_load(args.problem))
    assignment_raw = _load(args.assignment)
    if not isinstance(assignment_raw, dict) or "assignment" not in assignment_raw:
        print("assignment file must contain an 'assignment' object", file=sys.stderr)
        return 2
    assignment = {str(k): str(v) for k, v in assignment_raw["assignment"].items()}
    for mid, cid in assignment.items():
        if mid not in problem.machines:
            print(f"unknown machine {mid!r}", file=sys.stderr)
            return 2
        if cid not in [c.candidate_id for c in problem.machines[mid].candidates]:
            print(f"machine {mid!r} has no candidate {cid!r}", file=sys.stderr)
            return 2
    report = build_report(problem, assignment)
    _emit({"arithmetic": "exact rational", "report": report}, args.out)
    return 0 if report["hard_constraints_satisfied"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="planetapp")
    sub = parser.add_subparsers(dest="command", required=True)

    p_solve = sub.add_parser("solve", help="solve a problem file")
    p_solve.add_argument("problem")
    p_solve.add_argument("--out")
    p_solve.set_defaults(func=cmd_solve)

    p_verify = sub.add_parser("verify", help="verify an assignment independently")
    p_verify.add_argument("problem")
    p_verify.add_argument("assignment")
    p_verify.add_argument("--out")
    p_verify.set_defaults(func=cmd_verify)

    p_serve = sub.add_parser("serve", help="run the HTTP service")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.set_defaults(func=lambda a: build_server(a.host, a.port).serve_forever() or 0)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
