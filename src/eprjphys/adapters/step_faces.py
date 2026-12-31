"""Optional OpenCascade reader for trusted planar millimetre STEP contact faces."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import shapely

TOL_MM = 1e-5
_OCP_INSTALL_MSG = (
    "STEP requires optional OCP 8 (cadquery-ocp-novtk); "
    "install with: pip install cadquery-ocp-novtk"
)


@dataclass(frozen=True)
class Feet:
    sha256: str
    backend: str
    # Outward downward horizontal faces in STEP coordinates, mm.
    faces: tuple[tuple[float, shapely.Polygon], ...]
    lowest_mm: float
    # One-based IDs are only meaningful with this exact digest and importer version.
    face_solid_ids: tuple[int, ...]
    solid_count: int


@dataclass(frozen=True)
class StepFoot:
    """One downward planar contact face extracted from a STEP B-Rep solid."""

    solid_id: int
    z_mm: float
    polygon: shapely.Polygon
    exact_area_mm2: float | None = None
    has_curved_edges: bool = False
    is_coplanar_lowest: bool = False

    @property
    def area_mm2(self) -> float:
        return float(self.polygon.area)


@dataclass(frozen=True)
class StepContactFaces:
    """Extracted downward planar STEP contact faces with optional curve discretization."""

    sha256: str
    backend: str
    feet: tuple[StepFoot, ...]
    lowest_mm: float
    solid_count: int
    deflection_mm: float
    allow_curved_edges: bool

    @property
    def faces(self) -> tuple[tuple[float, shapely.Polygon], ...]:
        return tuple((foot.z_mm, foot.polygon) for foot in self.feet)

    @property
    def face_solid_ids(self) -> tuple[int, ...]:
        return tuple(foot.solid_id for foot in self.feet)


def _read_step_bytes(path: Path) -> bytes:
    with Path(path).open("rb") as stream:
        data = stream.read(8 * 1024**2 + 1)
    if not data or len(data) > 8 * 1024**2:
        raise ValueError("Expected a nonempty STEP up to 8 MiB")
    return data


def _classify_face_rings(
    rings: Sequence[Sequence[tuple[float, float]]],
) -> tuple[shapely.Polygon, ...]:
    """Classify outer shells and inner holes robustly using ``shapely.covers``.

    Using polygon containment depth (even = outer shell, odd = inner hole assigned to
    its smallest-area containing ring) handles non-convex faces and small disjoint
    features inside concave bays where bounding-box or area sorting alone can fail.
    """
    if not rings:
        raise ValueError("Expected at least one boundary wire on STEP face")
    ring_polys = [shapely.Polygon(ring) for ring in rings]
    for rp in ring_polys:
        if not rp.is_valid or rp.is_empty or not math.isfinite(rp.area) or rp.area <= 0.0:
            raise ValueError("Invalid STEP wire polygon")

    n = len(ring_polys)
    parents: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        pi = ring_polys[i]
        for j in range(n):
            if i == j:
                continue
            pj = ring_polys[j]
            if pj.area > pi.area and pj.covers(pi):
                parents[i].append(j)

    depths = [len(p) for p in parents]
    immediate_parent: dict[int, int] = {}
    for i in range(n):
        if depths[i] % 2 == 1:
            if not parents[i]:
                raise ValueError("Orphan hole wire in STEP face")
            immediate_parent[i] = min(parents[i], key=lambda j: ring_polys[j].area)

    polygons: list[shapely.Polygon] = []
    for i in range(n):
        if depths[i] % 2 == 0:
            holes = [
                rings[h]
                for h in range(n)
                if depths[h] % 2 == 1 and immediate_parent.get(h) == i
            ]
            poly = shapely.Polygon(rings[i], holes)
            if not poly.is_valid or poly.is_empty or poly.area < 1e-10:
                raise ValueError("Incomplete contact face or invalid polygon")
            polygons.append(poly)
    if not polygons:
        raise ValueError("No outer shell wire on STEP face")
    return tuple(polygons)


def read_step_feet(path: Path) -> Feet:
    """Read one local STEP model. No triangulated or bounding-box fallback."""
    data = _read_step_bytes(path)
    try:
        return _decode(data)
    except (ImportError, OSError, AttributeError) as exc:
        raise RuntimeError(_OCP_INSTALL_MSG) from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("OpenCascade could not validate STEP solids") from exc


def read_step_contact_faces(
    path: Path,
    *,
    allow_curved_edges: bool = True,
    deflection_mm: float = 0.002,
) -> StepContactFaces:
    """Read downward planar STEP contact faces, discretizing curved/filleted edges.

    Requires valid OCP B-Rep solids in millimetres. Raises ``RuntimeError`` when
    ``OCP`` is not installed; never falls back to bounding boxes or triangulation.
    """
    if type(allow_curved_edges) is not bool:
        raise ValueError("allow_curved_edges must be an explicit boolean")
    if (
        isinstance(deflection_mm, bool)
        or not isinstance(deflection_mm, (int, float))
        or not math.isfinite(float(deflection_mm))
        or not (1e-6 <= float(deflection_mm) <= 1.0)
    ):
        raise ValueError("deflection_mm must be finite within [1e-6, 1.0]")
    data = _read_step_bytes(path)
    try:
        return _decode_contact_faces(
            data,
            allow_curved_edges=allow_curved_edges,
            deflection_mm=float(deflection_mm),
        )
    except (ImportError, OSError, AttributeError) as exc:
        raise RuntimeError(_OCP_INSTALL_MSG) from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("OpenCascade could not validate STEP solids") from exc


def _load_validated_step_shape(data: bytes):
    import OCP
    from OCP.BRep import BRep_Tool
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.collections import Sequence_TCollection_AsciiString as Strings
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID, TopAbs_VERTEX
    from OCP.TopoDS import TopoDS_Iterator

    reader = STEPControl_Reader()
    if reader.ReadStream("feet.step", BytesIO(data)) != IFSelect_RetDone:
        raise ValueError("STEP read failed")
    model = reader.Model()
    if (
        not 1 <= model.NbEntities() <= 100000
        or model.GlobalCheck().NbFails()
        or any(
            model.IsErrorEntity(i) or model.IsUnknownEntity(i)
            for i in range(1, model.NbEntities() + 1)
        )
    ):
        raise ValueError("Malformed, unknown or excessive STEP entities")
    units = Strings()
    reader.FileUnits(units, Strings(), Strings())
    if not units.Length() or any(
        units.Value(i).ToCString() != "millimetre" for i in range(1, units.Length() + 1)
    ):
        raise ValueError("STEP requires explicit millimetre units")
    reader.SetSystemLengthUnit(1.0)
    if reader.NbRootsForTransfer() != 1 or reader.TransferRoots() != 1 or reader.NbShapes() != 1:
        raise ValueError("Require one transferable STEP root")
    if not reader.WS().TransferReader().LastCheckList().IsEmpty(False):
        raise ValueError("Incomplete or uncertain STEP transfer")
    shape = reader.OneShape()

    def solids(obj, depth=0):
        if obj.ShapeType() == TopAbs_SOLID:
            yield obj
            return
        if obj.ShapeType() != TopAbs_COMPOUND or depth >= 12:
            raise ValueError("Only solid feet or compounds of solids supported")
        it = TopoDS_Iterator(obj)
        while it.More():
            yield from solids(it.Value(), depth + 1)
            it.Next()

    if shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError("Invalid B-rep")
    for kind in (TopAbs_VERTEX, TopAbs_EDGE, TopAbs_FACE):
        if BRep_Tool.MaxTolerance_s(shape, kind) > TOL_MM:
            raise ValueError("B-rep tolerance exceeds contact tolerance")

    return OCP.__version__, list(solids(shape))


def _decode(data: bytes) -> Feet:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    ocp_version, solid_list = _load_validated_step_shape(data)

    def parts(parent, kind):
        exp = TopExp_Explorer(parent, kind)
        while exp.More():
            yield exp.Current()
            exp.Next()

    lowest = math.inf
    faces = []
    count = 0
    ids = []
    solid_count = 0
    for solid_count, solid in enumerate(solid_list, 1):
        volume = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, volume)
        if not volume.Mass() > 1e-12:
            raise ValueError("Expected positive oriented volume")
        for obj in parts(solid, TopAbs_FACE):
            count += 1
            if count > 2048:
                raise ValueError("Contact face budget exceeded")
            face = TopoDS.Face(obj)
            surf = BRepAdaptor_Surface(face)
            if surf.GetType() != GeomAbs_Plane:
                raise ValueError("Only planar STEP solids supported")
            normal = surf.Plane().Axis().Direction()
            if face.Orientation() not in (TopAbs_FORWARD, TopAbs_REVERSED):
                raise ValueError("Invalid face orientation")
            nz = normal.Z() * (-1 if face.Orientation() == TopAbs_REVERSED else 1)
            # A bevel or tilted land cannot silently disappear when other feet remain flat.
            if abs(nz) > 1e-10 and abs(abs(nz) - 1.0) > 1e-12:
                raise ValueError("Tilted STEP faces are outside the orthogonal-foot model")
            rings = []
            heights = []
            for w in parts(face, TopAbs_WIRE):
                wire = TopoDS.Wire(w)
                walk = BRepTools_WireExplorer(wire, face)
                points = []
                while walk.More():
                    if BRepAdaptor_Curve(walk.Current()).GetType() != GeomAbs_Line:
                        raise ValueError("Only straight STEP edges supported")
                    p = BRep_Tool.Pnt_s(walk.CurrentVertex())
                    if not all(math.isfinite(x) and abs(x) <= 1e5 for x in p.Coord()):
                        raise ValueError("Invalid STEP coordinates")
                    points.append((p.X(), p.Y()))
                    heights.append(p.Z())
                    walk.Next()
                if len(points) < 3 or len(points) != sum(1 for _ in parts(wire, TopAbs_EDGE)):
                    raise ValueError("Incomplete wire")
                rings.append(points)
            lowest = min(lowest, min(heights))
            if nz > -1 + 1e-12:
                continue
            if max(heights) - min(heights) > 1e-8:
                raise ValueError("Tilted contact plane")
            rings.sort(key=lambda ring: shapely.Polygon(ring).area, reverse=True)
            poly = shapely.Polygon(rings[0], rings[1:])
            area = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, area)
            if (
                not poly.is_valid
                or poly.area < 1e-10
                or not math.isclose(poly.area, area.Mass(), rel_tol=1e-8, abs_tol=1e-11)
            ):
                raise ValueError("Incomplete contact face or area mismatch")
            ids.append(solid_count)
            faces.append((min(heights), poly))
    if not faces:
        raise ValueError("No planar downward faces")
    return Feet(
        sha256(data).hexdigest(), ocp_version, tuple(faces), lowest, tuple(ids), solid_count
    )


def _dedupe_ring(points: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    for x, y in points:
        if not cleaned or math.hypot(x - cleaned[-1][0], y - cleaned[-1][1]) > 1e-12:
            cleaned.append((x, y))
    if (
        len(cleaned) >= 2
        and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= 1e-12
    ):
        cleaned.pop()
    return cleaned


def _decode_contact_faces(
    data: bytes,
    *,
    allow_curved_edges: bool,
    deflection_mm: float,
) -> StepContactFaces:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GCPnts import GCPnts_UniformDeflection
    from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import (
        TopAbs_EDGE,
        TopAbs_FACE,
        TopAbs_FORWARD,
        TopAbs_REVERSED,
        TopAbs_VERTEX,
        TopAbs_WIRE,
    )
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    ocp_version, solid_list = _load_validated_step_shape(data)

    def parts(parent, kind):
        exp = TopExp_Explorer(parent, kind)
        while exp.More():
            yield exp.Current()
            exp.Next()

    lowest = math.inf
    raw_feet: list[StepFoot] = []
    face_count = 0
    solid_count = 0

    for solid_count, solid in enumerate(solid_list, 1):
        volume = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, volume)
        if not volume.Mass() > 1e-12:
            raise ValueError("Expected positive oriented volume")

        for obj in parts(solid, TopAbs_FACE):
            face_count += 1
            if face_count > 2048:
                raise ValueError("Contact face budget exceeded")
            face = TopoDS.Face(obj)
            surf = BRepAdaptor_Surface(face)
            if surf.GetType() != GeomAbs_Plane:
                if not allow_curved_edges:
                    raise ValueError("Only planar STEP solids supported")
                for vtx in parts(face, TopAbs_VERTEX):
                    p = BRep_Tool.Pnt_s(TopoDS.Vertex(vtx))
                    if not all(math.isfinite(x) and abs(x) <= 1e5 for x in p.Coord()):
                        raise ValueError("Invalid STEP coordinates")
                    lowest = min(lowest, p.Z())
                continue
            normal = surf.Plane().Axis().Direction()
            if face.Orientation() not in (TopAbs_FORWARD, TopAbs_REVERSED):
                raise ValueError("Invalid face orientation")
            nz = normal.Z() * (-1 if face.Orientation() == TopAbs_REVERSED else 1)
            if not allow_curved_edges and abs(nz) > 1e-10 and abs(abs(nz) - 1.0) > 1e-12:
                raise ValueError("Tilted STEP faces are outside the orthogonal-foot model")
            if nz > -1 + 1e-12:
                # Non-downward planar faces still contribute vertex heights to lowest_mm.
                for w in parts(face, TopAbs_WIRE):
                    walk = BRepTools_WireExplorer(TopoDS.Wire(w), face)
                    while walk.More():
                        p = BRep_Tool.Pnt_s(walk.CurrentVertex())
                        if not all(math.isfinite(x) and abs(x) <= 1e5 for x in p.Coord()):
                            raise ValueError("Invalid STEP coordinates")
                        lowest = min(lowest, p.Z())
                        walk.Next()
                continue

            # Adaptively tighten curved-edge discretization if chord sagitta area error > 1e-4.
            area_props = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, area_props)
            exact_area = float(area_props.Mass())
            max_attempts = 4
            cur_defl = deflection_mm
            polys: tuple[shapely.Polygon, ...] = ()
            face_has_curved = False
            for attempt in range(max_attempts):
                rings = []
                heights = []
                face_has_curved = False
                for w in parts(face, TopAbs_WIRE):
                    wire = TopoDS.Wire(w)
                    walk = BRepTools_WireExplorer(wire, face)
                    points = []
                    walked_edges = 0
                    while walk.More():
                        walked_edges += 1
                        edge = walk.Current()
                        adaptor = BRepAdaptor_Curve(edge)
                        curve_type = adaptor.GetType()
                        if curve_type == GeomAbs_Line:
                            p = BRep_Tool.Pnt_s(walk.CurrentVertex())
                            if not all(math.isfinite(x) and abs(x) <= 1e5 for x in p.Coord()):
                                raise ValueError("Invalid STEP coordinates")
                            points.append((p.X(), p.Y()))
                            heights.append(p.Z())
                        else:
                            if not allow_curved_edges:
                                raise ValueError("Only straight STEP edges supported")
                            face_has_curved = True
                            algo = GCPnts_UniformDeflection(adaptor, cur_defl)
                            if not algo.IsDone() or algo.NbPoints() < 2:
                                raise ValueError("Could not discretize curved STEP edge")
                            params = [algo.Parameter(i) for i in range(1, algo.NbPoints() + 1)]
                            if edge.Orientation() == TopAbs_REVERSED:
                                params.reverse()
                            for u in params[:-1]:
                                p = adaptor.Value(u)
                                if not all(math.isfinite(x) and abs(x) <= 1e5 for x in p.Coord()):
                                    raise ValueError("Invalid STEP coordinates")
                                points.append((p.X(), p.Y()))
                                heights.append(p.Z())
                        walk.Next()
                    edge_count = sum(1 for _ in parts(wire, TopAbs_EDGE))
                    if walked_edges != edge_count:
                        raise ValueError("Incomplete wire")
                    deduped = _dedupe_ring(points)
                    if len(deduped) < 3:
                        raise ValueError("Incomplete wire")
                    rings.append(deduped)

                if not heights:
                    raise ValueError("Empty wire on contact face")
                lowest = min(lowest, min(heights))
                if max(heights) - min(heights) > max(1e-8, TOL_MM):
                    raise ValueError("Tilted contact plane")

                polys = _classify_face_rings(rings)
                total_poly_area = math.fsum(p.area for p in polys)
                rel_tol = 1e-4 if face_has_curved else 1e-8
                if math.isclose(total_poly_area, exact_area, rel_tol=rel_tol, abs_tol=1e-11):
                    break
                if not face_has_curved or attempt + 1 >= max_attempts:
                    raise ValueError("Incomplete contact face or area mismatch")
                cur_defl *= 0.25
            z_face = min(heights)
            for poly in polys:
                raw_feet.append(
                    StepFoot(
                        solid_id=solid_count,
                        z_mm=z_face,
                        polygon=poly,
                        exact_area_mm2=exact_area if len(polys) == 1 else float(poly.area),
                        has_curved_edges=face_has_curved,
                        is_coplanar_lowest=False,
                    )
                )

    if not raw_feet:
        raise ValueError("No planar downward faces")

    annotated = tuple(
        StepFoot(
            solid_id=foot.solid_id,
            z_mm=foot.z_mm,
            polygon=foot.polygon,
            exact_area_mm2=foot.exact_area_mm2,
            has_curved_edges=foot.has_curved_edges,
            is_coplanar_lowest=abs(foot.z_mm - lowest) <= TOL_MM,
        )
        for foot in raw_feet
    )
    return StepContactFaces(
        sha256=sha256(data).hexdigest(),
        backend=ocp_version,
        feet=annotated,
        lowest_mm=lowest,
        solid_count=solid_count,
        deflection_mm=deflection_mm,
        allow_curved_edges=allow_curved_edges,
    )
