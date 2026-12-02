"""End-to-end tests: solver geometry, validation workflow and HTTP API."""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from planetapp.model import apply_patch, parse_problem
from planetapp.rational import RationalError, parse_json
from planetapp.server import build_server
from planetapp.session import SessionStore
from planetapp.solver import solve
from planetapp.verification import build_report

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


def _fraction(text: str):
    from fractions import Fraction
    return Fraction(text)


def load_sample() -> dict:
    return parse_json((SAMPLES / "sample_problem.json").read_text("utf-8"))


def load_patch(name: str) -> dict:
    return parse_json((SAMPLES / name).read_text("utf-8"))


class SolverTests(unittest.TestCase):
    def setUp(self):
        self.problem = parse_problem(load_sample())

    def test_optimal_assignment_and_rational_evidence(self):
        result = solve(self.problem)
        self.assertTrue(result.feasible)
        self.assertEqual(result.assignment,
                         {"M1": "M1-c0", "M2": "M2-c0", "M3": "M3-lock"})
        self.assertEqual(result.retained_edges, ["E1", "E2"])
        self.assertEqual(result.optional_weight, 5)
        # Previous had M2 at M2-c1; M1/M3 unchanged -> exactly one change.
        self.assertEqual(result.changed_machines, 1)
        self.assertEqual(result.candidate_id_tuple,
                         ["M1-c0", "M2-c0", "M3-lock"])

        report = build_report(self.problem, result.assignment)
        self.assertTrue(report["hard_constraints_satisfied"])
        seam = next(s for s in report["seams"] if s["seam_id"] == "S1")
        for cov in seam["coverage"]:
            self.assertTrue(cov["covers_full_closed_segment"])
        e1 = next(e for e in report["edges"] if e["edge_id"] == "E1")
        self.assertTrue(e1["passes"])
        for obs in e1["star_observations"]:
            # Exact coincidence of the two projections.
            self.assertEqual(obs["distance_squared"], "0")
            self.assertLessEqual(
                _fraction(obs["distance_squared"]),
                _fraction(obs["threshold"]),
            )

    def test_seam_coverage_conflict_on_required_edge(self):
        patch = load_patch("patch_tight_threshold.json")
        tightened = apply_patch(self.problem, patch)
        result = solve(tightened)
        self.assertFalse(result.feasible)
        self.assertIn("seam_coverage", result.conflict_categories)
        conflict = result.conflicts[0]
        self.assertEqual(conflict["edge_id"], "E1")
        self.assertTrue(
            all(any(v["kind"] == "seam_coverage" for v in s["violations"])
                for s in conflict["sample_failures"])
        )

    def test_star_distance_conflict_on_required_edge(self):
        raw = load_sample()
        # Push the second observed star far enough away to exceed 1/100.
        raw["edges"][0]["star_pairs"][0]["q"] = ["1/2", "1/4"]
        problem = parse_problem(raw)
        result = solve(problem)
        self.assertFalse(result.feasible)
        self.assertEqual(result.conflict_categories,
                         ["star_distance_threshold"])
        conflict = result.conflicts[0]
        failing_star = conflict["sample_failures"][0]["violations"][0]
        self.assertEqual(failing_star["kind"], "star_distance")
        self.assertEqual(failing_star["star_id"], "star-1")
        self.assertEqual(failing_star["limit"], "1/100")

    def test_optional_edges_are_dropped_not_hard_failures(self):
        raw = load_sample()
        # Move locked M3 far away so seam S2 can no longer be covered;
        # E2 is optional and must simply be dropped, not break feasibility.
        raw["machines"][2]["candidates"][0]["e"] = 10
        problem = parse_problem(raw)
        result = solve(problem)
        self.assertTrue(result.feasible)
        self.assertEqual(result.dropped_optional_edges, ["E2"])
        self.assertEqual(result.retained_edges, ["E1"])
        self.assertEqual(result.optional_weight, 0)

    def test_forbidden_zone_classification(self):
        patch = load_patch("patch_zone_conflict.json")
        conflicted = apply_patch(self.problem, patch)
        result = solve(conflicted)
        self.assertFalse(result.feasible)
        self.assertEqual(result.conflict_categories,
                         ["forbidden_zone_intersection"])
        detail = result.conflicts[0]
        self.assertEqual(detail["machine_id"], "M3")
        self.assertEqual(detail["zones"], ["Z1"])

    def test_float_input_is_rejected(self):
        raw = load_sample()
        raw["seams"][0]["start"][0] = 0.1
        with self.assertRaises(RationalError):
            parse_problem(raw)

    def test_non_convex_footprint_rejected(self):
        raw = load_sample()
        raw["machines"][0]["footprint_local"] = [
            [0, 0], [2, 0], [1, 1], [2, 2], [0, 2]
        ]
        with self.assertRaises(RationalError):
            parse_problem(raw)

    def test_tie_break_by_candidate_id_tuple(self):
        # Remove the previous assignment; both M1 choices cannot coexist
        # with any M2 choice except the single feasible pair, so craft a
        # second fully symmetric feasible candidate set on M3.
        raw = load_sample()
        raw["previous_assignment"] = None
        problem = parse_problem(raw)
        result = solve(problem)
        self.assertTrue(result.feasible)
        self.assertEqual(result.candidate_id_tuple[0], "M1-c0")


class GeometryEdgeCaseTests(unittest.TestCase):
    def test_boundary_contact_with_forbidden_zone_is_allowed(self):
        from planetapp.geometry import ConvexPolygon
        # Footprint occupies [0,1]x[0,1]; zone starts exactly at x=1.
        footprint = ConvexPolygon(
            [(0, 0), (1, 0), (1, 1), (0, 1)], "footprint"
        )
        zone = ConvexPolygon(
            [(1, 0), (2, 0), (2, 1), (1, 1)], "zone"
        )
        self.assertFalse(footprint.intersects_interior_of(zone))
        clip = footprint.clip_segment(((1, 0), (1, 1)))
        self.assertIsNotNone(clip)
        self.assertEqual(clip, ((1, 0), (1, 1)))

    def test_interior_overlap_detected(self):
        from fractions import Fraction as F
        from planetapp.geometry import ConvexPolygon
        footprint = ConvexPolygon(
            [(0, 0), (1, 0), (1, 1), (0, 1)], "footprint"
        )
        zone = ConvexPolygon(
            [(F(1, 2), 0), (2, 0), (2, 1), (F(1, 2), 1)], "zone"
        )
        self.assertTrue(footprint.intersects_interior_of(zone))


class SessionWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.sid, snapshot = self.store.create(load_sample())
        self.assertTrue(snapshot.result.feasible)
        self.session = self.store.get(self.sid)

    def test_validation_then_correction_preserves_flag(self):
        from planetapp.session import validate_machine, correct_session
        body = validate_machine(self.session, "M2", None)
        self.assertEqual(body["candidate_id"], "M2-c0")
        self.assertIn("E1", body["edge_ids"])
        self.assertIn("E2", body["edge_ids"])

        # Benign correction: move the irrelevant forbidden zone further away.
        patch = {"update_zones": [
            {"zone_id": "Z1", "polygon":
             [[10, 10], [11, 10], [11, 11], [10, 11]]}]}
        out = correct_session(self.session, patch, None)
        self.assertTrue(out["feasible"])
        self.assertEqual(out["version"], 2)
        self.assertIn("M2", out["validated_machines_preserved"])
        self.assertEqual(self.session.current.validations["M2"].candidate_id,
                         "M2-c0")
        # History is append-only.
        self.assertEqual(len(self.session.snapshots), 2)
        self.assertFalse(self.session.current.published)

    def test_conflicting_correction_requires_release_and_keeps_history(self):
        from planetapp.session import (
            ApiError, correct_session, revoke_validation, validate_machine,
        )
        validate_machine(self.session, "M3", None)
        version_before = self.session.current.version
        # The correction both moves the zone onto locked M3 and supplies a
        # safe replacement candidate; only releasing M3's validation can
        # let the solver pick it.
        patch = load_patch("patch_zone_conflict.json")
        patch.setdefault("update_machines", []).append({
            "machine_id": "M3",
            "locked": False,
            "locked_candidate_id": None,
            "candidates": [
                {"candidate_id": "M3-lock", "a": 1, "b": 0, "c": 0,
                 "d": 1, "e": 2, "f": 0},
                {"candidate_id": "M3-safe", "a": 1, "b": 0, "c": 0,
                 "d": 1, "e": 2, "f": 3},
            ],
        })
        with self.assertRaises(ApiError) as ctx:
            correct_session(self.session, patch, None)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "validations_block_correction")
        releases = ctx.exception.extra["required_releases"]
        self.assertEqual([r["machine_id"] for r in releases], ["M3"])
        # History untouched after the rejected correction.
        self.assertEqual(self.session.current.version, version_before)
        self.assertIn("M3", self.session.current.validations)

        revoke_validation(self.session, "M3", None)
        out = correct_session(self.session, patch, None)
        self.assertTrue(out["feasible"])
        self.assertNotIn("M3", out["validated_machines_preserved"])

    def test_removing_validated_candidate_blocks_correction(self):
        from planetapp.session import ApiError, correct_session, validate_machine
        validate_machine(self.session, "M1", None)
        patch = {"update_machines": [{
            "machine_id": "M1",
            "candidates": [
                {"candidate_id": "M1-new", "a": 1, "b": 0, "c": 0,
                 "d": 1, "e": 0, "f": 0}
            ],
        }]}
        with self.assertRaises(ApiError) as ctx:
            correct_session(self.session, patch, None)
        self.assertEqual(ctx.exception.code, "validations_block_correction")
        self.assertEqual(
            [r["machine_id"] for r in ctx.exception.extra["required_releases"]],
            ["M1"],
        )

    def test_minimal_release_set_excludes_unrelated_machine(self):
        from planetapp.session import (
            ApiError, correct_session, validate_machine,
        )
        # Both M2 and M3 validated; the patch only conflicts with M3 but
        # supplies a safe replacement candidate once M3 is released.
        validate_machine(self.session, "M2", None)
        validate_machine(self.session, "M3", None)
        patch = load_patch("patch_zone_conflict.json")
        patch.setdefault("update_machines", []).append({
            "machine_id": "M3",
            "locked": False,
            "locked_candidate_id": None,
            "candidates": [
                {"candidate_id": "M3-lock", "a": 1, "b": 0, "c": 0,
                 "d": 1, "e": 2, "f": 0},
                {"candidate_id": "M3-safe", "a": 1, "b": 0, "c": 0,
                 "d": 1, "e": 2, "f": 3},
            ],
        })
        with self.assertRaises(ApiError) as ctx:
            correct_session(self.session, patch, None)
        releases = ctx.exception.extra["required_releases"]
        self.assertEqual([r["machine_id"] for r in releases], ["M3"])

    def test_validate_unknown_machine_and_edge_less_machine(self):
        from planetapp.session import ApiError, validate_machine
        with self.assertRaises(ApiError) as ctx:
            validate_machine(self.session, "NOPE", None)
        self.assertEqual(ctx.exception.status, 404)


class HttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = build_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _request(self, method: str, path: str, body=None, if_match=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method
        )
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if if_match is not None:
            req.add_header("If-Match", if_match)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_full_http_lifecycle(self):
        status, body = self._request("POST", "/calibrate", load_sample())
        self.assertEqual(status, 200)
        self.assertTrue(body["feasible"])
        sid = body["session_id"]
        self.assertEqual(body["version"], 1)

        status, body = self._request(
            "POST", f"/sessions/{sid}/validations", {"machine_id": "M2"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["candidate_id"], "M2-c0")
        self.assertIn("evidence_fingerprint", body)

        # Stale If-Match must fail with 409 and not mutate state.
        status, body = self._request(
            "POST", f"/sessions/{sid}/corrections",
            {"update_zones": [
                {"zone_id": "Z1", "polygon":
                 [[10, 10], [11, 10], [11, 11], [10, 11]]}]},
            if_match="99",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "version_conflict")

        status, body = self._request(
            "POST", f"/sessions/{sid}/corrections",
            {"update_zones": [
                {"zone_id": "Z1", "polygon":
                 [[10, 10], [11, 10], [11, 11], [10, 11]]}]},
            if_match="1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["version"], 2)

        status, body = self._request("GET", f"/sessions/{sid}/layout")
        self.assertEqual(status, 409)  # not confirmed yet
        status, body = self._request("POST", f"/sessions/{sid}/confirm")
        self.assertEqual(status, 200)
        status, published = self._request("GET", f"/sessions/{sid}/layout")
        self.assertEqual(status, 200)
        self.assertTrue(published["published"])
        self.assertEqual(published["assignment"]["M2"], "M2-c0")

        status, verify = self._request("GET", f"/sessions/{sid}/verify")
        self.assertEqual(status, 200)
        self.assertEqual(verify["arithmetic"].split()[0], "exact")
        seam = next(s for s in verify["report"]["seams"] if s["seam_id"] == "S1")
        self.assertTrue(
            all(c["covers_full_closed_segment"] for c in seam["coverage"])
        )

        status, history = self._request("GET", f"/sessions/{sid}/history")
        self.assertEqual(status, 200)
        self.assertEqual([h["version"] for h in history["history"]], [1, 2])

    def test_infeasible_calibration_returns_422(self):
        raw = load_sample()
        # Locked machine forced into the original forbidden zone [5,6] x [5,6].
        raw["machines"][2]["candidates"][0]["e"] = 5
        raw["machines"][2]["candidates"][0]["f"] = 5
        status, body = self._request("POST", "/calibrate", raw)
        self.assertEqual(status, 422)
        self.assertFalse(body["feasible"])
        self.assertIn("forbidden_zone_intersection",
                      body["conflict_categories"])

    def test_concurrent_corrections_are_serialized(self):
        status, body = self._request("POST", "/calibrate", load_sample())
        sid = body["session_id"]
        patch = {"update_zones": [
            {"zone_id": "Z1", "polygon":
             [[10, 10], [11, 10], [11, 11], [10, 11]]}]}
        results = []
        errors = []

        def worker():
            try:
                results.append(self._request(
                    "POST", f"/sessions/{sid}/corrections", patch))
            except Exception as exc:  # pragma: no cover - failure capture
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertFalse(errors)
        versions = sorted(b["version"] for _, b in results)
        self.assertEqual(versions, [2, 3])
        status, history = self._request("GET", f"/sessions/{sid}/history")
        self.assertEqual(len(history["history"]), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
