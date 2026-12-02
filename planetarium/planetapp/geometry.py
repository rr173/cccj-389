"""Exact rational 2-D geometry used by the stitching solver.

Conventions
-----------
* A point is ``(Fraction, Fraction)``.
* A polygon is an ordered list of points (either orientation is accepted);
  every footprint / forbidden zone is required to be convex and non-degenerate.
* All predicates are closed-world: boundary contact counts as covering.
"""
from __future__ import annotations

from fractions import Fraction
from typing import Iterable, Sequence

from .rational import RationalError

Point = tuple[Fraction, Fraction]
Segment = tuple[Point, Point]


def cross(o: Point, a: Point, b: Point) -> Fraction:
    """Signed cross product of vectors o->a and o->b."""
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def sub(a: Point, b: Point) -> Point:
    return a[0] - b[0], a[1] - b[1]


def dot(a: Point, b: Point) -> Fraction:
    return a[0] * b[0] + a[1] * b[1]


def squared_distance(a: Point, b: Point) -> Fraction:
    d = sub(a, b)
    return dot(d, d)


def ensure_convex_polygon(poly: Sequence[Point], name: str) -> list[Point]:
    """Validate a polygon: >=3 distinct points, strict convexity, no self edge."""
    if len(poly) < 3:
        raise RationalError(f"{name}: a polygon needs at least 3 vertices")
    if len(set(poly)) != len(poly):
        raise RationalError(f"{name}: duplicate polygon vertices")
    area = sum(
        poly[i][0] * poly[j][1] - poly[i][1] * poly[j][0]
        for i, j in ((i, (i + 1) % len(poly)) for i in range(len(poly)))
    )
    if area == 0:
        raise RationalError(f"{name}: degenerate zero-area polygon")
    sign = 1 if area > 0 else -1
    n = len(poly)
    for i in range(n):
        c = cross(poly[i], poly[(i + 1) % n], poly[(i + 2) % n]) * sign
        if c <= 0:
            raise RationalError(
                f"{name}: polygon must be strictly convex (vertex {i} fails)"
            )
    return list(poly)


class ConvexPolygon:
    """A convex polygon supporting exact containment / intersection queries."""

    def __init__(self, vertices: Sequence[Point], name: str = "polygon"):
        self.name = name
        self.vertices = ensure_convex_polygon(vertices, name)
        self._sign = 1 if self._signed_area() > 0 else -1
        self.edges = list(
            zip(self.vertices, self.vertices[1:] + self.vertices[:1])
        )

    def _signed_area(self) -> Fraction:
        return sum(
            self.vertices[i][0] * self.vertices[j][1]
            - self.vertices[i][1] * self.vertices[j][0]
            for i, j in (
                (i, (i + 1) % len(self.vertices))
                for i in range(len(self.vertices))
            )
        )

    def _side(self, edge_index: int, r: Point) -> Fraction:
        p, q = self.edges[edge_index]
        return cross(p, q, r) * self._sign

    def contains_point(self, r: Point) -> bool:
        """Closed containment: boundary contact is inside."""
        return all(self._side(i, r) >= 0 for i in range(len(self.edges)))

    def clip_segment(self, segment: Segment) -> Segment | None:
        """Intersect a closed segment with this polygon.

        Returns the clipped segment (possibly a single point) or ``None``
        when the intersection is empty.  Uses half-plane interval clipping
        with a parameter t in [0, 1], all arithmetic exact.
        """
        a, b = segment
        low, high = Fraction(0), Fraction(1)
        for i, (p, q) in enumerate(self.edges):
            # f(r) = cross(p,q,r) * sign >= 0 on the polygon.
            fa = self._side(i, a)
            fb = self._side(i, b)
            if fa >= 0 and fb >= 0:
                continue
            if fa < 0 and fb < 0:
                return None
            # Strictly crossing: root t = fa / (fa - fb).
            t = fa / (fa - fb)
            if fa < 0:
                # a outside, b inside -> lower bound.
                if t > low:
                    low = t
            else:
                if t < high:
                    high = t
            if low > high:
                return None
        if low > high:
            return None

        def at(t: Fraction) -> Point:
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t

        return at(low), at(high)

    def intersects_interior_of(self, other: "ConvexPolygon") -> bool:
        """True iff the interiors of two convex polygons intersect.

        Separating-axis theorem on edge normals.  Polygons that only meet
        at boundaries (touch) yield ``False``.
        """
        for poly in (self, other):
            for p, q in poly.edges:
                edge = sub(q, p)
                # Normal direction sign is irrelevant for an SAT projection.
                def proj(r: Point, edge: Point = edge) -> Fraction:
                    return r[0] * edge[1] - r[1] * edge[0]

                a_vals = [proj(v) for v in self.vertices]
                b_vals = [proj(v) for v in other.vertices]
                if max(a_vals) <= min(b_vals) or max(b_vals) <= min(a_vals):
                    return False
        return True


def transform_point(matrix: dict, p: Point) -> Point:
    """Apply an affine matrix ``{a,b,c,d,e,f}`` mapping x' = a*x + b*y + e."""
    x, y = p
    return (
        matrix["a"] * x + matrix["b"] * y + matrix["e"],
        matrix["c"] * x + matrix["d"] * y + matrix["f"],
    )


def transform_polygon(matrix: dict, poly: Iterable[Point]) -> list[Point]:
    return [transform_point(matrix, p) for p in poly]
