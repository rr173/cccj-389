#!/usr/bin/env python3
"""Generate the canonical sample problem used by tests and documentation.

Geometry (all rational):
  M1-c0 footprint -> [0,1] x [0,1]      M2-c0 -> [1,2] x [0,1]
  M3 (locked)     -> [2,3] x [0,1]
  Overlaps: M1/M2 share [1/2,1] x [0,1]; M2/M3 share [2,5/2] x [0,1].
  Seam S1 lies inside the M1/M2 overlap, S2 inside the M2/M3 overlap,
  so each closed seam segment is covered by both endpoint footprints.
"""
from __future__ import annotations

import json
import os

PROBLEM = {
    "machines": [
        {
            "machine_id": "M1",
            "footprint_local": [[0, 0], [1, 0], [1, 1], [0, 1]],
            "candidates": [
                {"candidate_id": "M1-c0", "a": 1, "b": 0, "c": 0, "d": 1,
                 "e": 0, "f": 0},
                # Shifted half a unit left: loses the overlap, infeasible
                # for the required seam but kept as a decoy candidate.
                {"candidate_id": "M1-c1", "a": 1, "b": 0, "c": 0, "d": 1,
                 "e": "-1/2", "f": 0},
            ],
        },
        {
            "machine_id": "M2",
            # Local footprint is wider so that its projection overlaps both
            # neighbors with genuine 2-D area (shift +1 gives [1/2,5/2]).
            "footprint_local": [
                ["-1/2", 0], ["3/2", 0], ["3/2", 1], ["-1/2", 1]
            ],
            "candidates": [
                {"candidate_id": "M2-c0", "a": 1, "b": 0, "c": 0, "d": 1,
                 "e": 1, "f": 0},
                {"candidate_id": "M2-c1", "a": 1, "b": 0, "c": 0, "d": 1,
                 "e": "5/2", "f": 0},
            ],
        },
        {
            "machine_id": "M3",
            "footprint_local": [[0, 0], [1, 0], [1, 1], [0, 1]],
            "locked": True,
            "locked_candidate_id": "M3-lock",
            "candidates": [
                {"candidate_id": "M3-lock", "a": 1, "b": 0, "c": 0, "d": 1,
                 "e": 2, "f": 0},
            ],
        },
    ],
    "seams": [
        # Inside M1/M2 overlap [1/2,1] x [0,1].
        {"seam_id": "S1", "start": ["3/5", "1/4"], "end": ["4/5", "3/4"]},
        # Horizontal segment fully inside M2/M3 overlap [2,5/2] x [0,1].
        {"seam_id": "S2", "start": ["21/10", "1/2"], "end": ["12/5", "1/2"]},
    ],
    "forbidden_zones": [
        {"zone_id": "Z1", "polygon": [[5, 5], [6, 5], [6, 6], [5, 6]]}
    ],
    "edges": [
        {
            "edge_id": "E1",
            "machine_a": "M1",
            "machine_b": "M2",
            "seam_id": "S1",
            "threshold": "1/100",
            "required": True,
            "weight": 1,
            "star_pairs": [
                # Chosen so the two local observations project to the same
                # screen point under M1-c0 / M2-c0 (distance squared = 0).
                {"star_id": "star-1",
                 "p": ["3/5", "1/4"], "q": ["-2/5", "1/4"]},
                {"star_id": "star-2",
                 "p": ["4/5", "3/4"], "q": ["-1/5", "3/4"],
                 "threshold": "1/25"},
            ],
        },
        {
            "edge_id": "E2",
            "machine_a": "M2",
            "machine_b": "M3",
            "seam_id": "S2",
            "threshold": "1/100",
            "required": False,
            "weight": 5,
            "star_pairs": [
                # M2-c0 maps (11/10,1/2) to (21/10,1/2); M3-lock maps
                # (1/10,1/2) to the same screen point -> exact coincidence.
                {"star_id": "star-3",
                 "p": ["11/10", "1/2"], "q": ["1/10", "1/2"]}
            ],
        },
    ],
    "previous_assignment": {"M1": "M1-c0", "M2": "M2-c1", "M3": "M3-lock"},
}

# Move the forbidden zone onto locked M3's footprint [2,3] x [0,1] while
# staying strictly east of M2's right edge at x = 5/2, so only M3 conflicts.
PATCH_ZONE_CONFLICT = {
    "update_zones": [
        {"zone_id": "Z1", "polygon": [
            ["51/20", "-1/5"], ["11/4", "-1/5"],
            ["11/4", "1/5"], ["51/20", "1/5"]]}
    ]
}

# Extend S1 past both footprints' shared overlap: pure seam-coverage conflict.
PATCH_TIGHT_THRESHOLD = {
    "update_seams": [
        {"seam_id": "S1",
         "start": ["3/5", "1/4"], "end": ["7/4", "3/4"]}
    ]
}


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "sample_problem.json"), "w",
              encoding="utf-8") as handle:
        json.dump(PROBLEM, handle, indent=2, ensure_ascii=False)
    with open(os.path.join(here, "patch_zone_conflict.json"), "w",
              encoding="utf-8") as handle:
        json.dump(PATCH_ZONE_CONFLICT, handle, indent=2, ensure_ascii=False)
    with open(os.path.join(here, "patch_tight_threshold.json"), "w",
              encoding="utf-8") as handle:
        json.dump(PATCH_TIGHT_THRESHOLD, handle, indent=2, ensure_ascii=False)
    print("wrote sample problem and patches into", here)


if __name__ == "__main__":
    main()
