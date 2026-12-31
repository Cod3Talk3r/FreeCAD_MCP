import asyncio
import math
import os
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HELIX_RADIUS = 10.0
PITCH = 1.5
TURNS = 3.25
BASE_RADIUS = 10.0
BASE_HEIGHT = 10.0
ANGLES = [0.0, 45.0, 90.0, 180.0, 270.0]
TURNS_INDEX = [0, 1, 2]
CORNER_TOL_MM = 0.001
RADIAL_MARGIN_MM = 1.2

# Genuinely asymmetric profile: unequal flank widths, shifted top.
ASYMMETRIC_PROFILE = [
    {"x": -0.8, "y": 0.0},
    {"x": 0.2, "y": 0.0},
    {"x": 0.6, "y": 1.0},
    {"x": -0.2, "y": 1.0},
]
# Outside part (x >= 0) and inside part (x <= 0) corner coordinates (radial, axial).
ASYMMETRIC_OUTSIDE_CORNERS = [(0.0, 0.0), (0.2, 0.0), (0.6, 1.0), (0.0, 1.0)]
ASYMMETRIC_INSIDE_CORNERS = [(-0.8, 0.0), (0.0, 0.0), (0.0, 1.0), (-0.2, 1.0)]


def _local(point, center, ex, ey):
    dx = point["x"] - center[0]
    dy = point["y"] - center[1]
    dz = point["z"] - center[2]
    radial = dx * ex + dy * ey
    axial = dz
    return radial, axial


def _endpoints(section):
    out = []
    for edge in section.get("edges") or []:
        for key in ("start", "end"):
            p = edge.get(key)
            if p:
                out.append({
                    "edge_index": edge.get("index"),
                    "key": key,
                    "x": float(p["x"]),
                    "y": float(p["y"]),
                    "z": float(p["z"]),
                })
    return out


def _current_turn_endpoints(section, center, ex, ey):
    # Isolate the current turn's profile section; exclude base-cylinder boundaries
    # at z=0 and z=BASE_HEIGHT, and adjacent-turn boundaries.
    pts = []
    for ep in _endpoints(section):
        radial, axial = _local(ep, center, ex, ey)
        # The unchanged cylinder's bottom rim is not a swept profile corner.
        if abs(radial) < 1e-6 and abs(ep['z']) < 1e-6 and center[2] > 0.1:
            continue
        if abs(radial) <= RADIAL_MARGIN_MM and -0.2 <= axial <= 1.2:
            pts.append({**ep, "radial": radial, "axial": axial})
    return pts


def _corner_distance(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _match_corners(measured, expected):
    if not measured:
        return float("inf"), float("inf"), False
    max_miss = max(
        min(_corner_distance(exp, (m["radial"], m["axial"])) for m in measured)
        for exp in expected
    )
    max_extra = max(
        min(_corner_distance((m["radial"], m["axial"]), exp) for exp in expected)
        for m in measured
    )
    ok = max_miss <= CORNER_TOL_MM and max_extra <= CORNER_TOL_MM
    return max_miss, max_extra, ok


async def _call(session, name, error=False, **kwargs):
    base = {"document_id": "sketch_helix", "workspace": str(os.environ.get("HELIX_TEST_WORKSPACE", "/tmp"))}
    reply = await session.call_tool(name, {"params": base | kwargs})
    assert reply.is_error == error, reply
    return reply.structured_content or {}


async def _section_at(c, pipe_name, turn, angle_deg, expected_corners, side, handed, pitch=PITCH):
    t = 2.0 * math.pi * turn + math.radians(angle_deg)
    z = pitch * t / (2.0 * math.pi)
    cx = HELIX_RADIUS * math.cos(t)
    cy = HELIX_RADIUS * math.sin(t) * (1 if handed == 'right' else -1)
    rlen = math.hypot(cx, cy)
    ex, ey = cx / rlen, cy / rlen
    # Plane containing the helix axis (Z) and the radial direction: normal is
    # circumferential (perpendicular to both axis and radial).
    normal = [ey, -ex, 0.0]
    reference = [ex, ey, 0.0]
    label = f"turn={turn} angle={angle_deg} z={z:.4f}"
    reply = await c(
        "topology_inspection",
        object_name=pipe_name,
        section_origin=[0.0, 0.0, z],
        section_normal=normal,
        section_reference=reference,
        section_sample_count=0,
        section_half_plane=True,
    )
    sec = reply.get("section") or {}
    measured = _current_turn_endpoints(sec, [cx, cy, z], ex, ey)
    max_miss, max_extra, ok = _match_corners(measured, expected_corners)
    sec["computed"] = {
        "label": label,
        "center": [cx, cy, z],
        "measured_endpoints": measured,
        "corner_ok": ok,
        "corner_max_miss": max_miss,
        "corner_max_extra": max_extra,
        "corner_detail": f"miss={max_miss:.6f} extra={max_extra:.6f} n={len(measured)} status={sec.get('status')} curves={sec.get('curve_count')}",
        "side": side,
    }
    return sec


async def _build_case(
    session, doc_id, handed, op_type, profile_vertices, profile_name, feature_name,
    expected_corners, side,
):
    params = {"document_id": doc_id, "workspace": os.environ.get("HELIX_TEST_WORKSPACE", "/tmp")}

    async def c(name, error=False, **kw):
        reply = await session.call_tool(name, {"params": params | kw})
        assert reply.is_error == error, [item.model_dump() for item in reply.content]
        return reply.structured_content or {}

    await c("create_document")
    await c("create_body", body_name="HelixBody")
    await c("create_sketch", sketch_name="BaseSketch", body_name="HelixBody", principal_plane="XY", local_offset=[0.0, 0.0, 0.0])
    await c("sketch_add_circle", sketch_name="BaseSketch", center_x=0.0, center_y=0.0, radius=BASE_RADIUS)
    await c("sketch_pad", sketch_name="BaseSketch", pad_name="BasePad", body_name="HelixBody", length=BASE_HEIGHT)
    base_diag = await c("shape_diagnostics", object_name="BasePad")
    base_ps = (base_diag.get("per_solid") or [{}])[0]
    base_volume = float(base_ps.get("volume", 0.0) or 0.0)
    base_valid = bool(base_diag.get("is_valid"))

    await c("create_sketch", sketch_name=profile_name, body_name="HelixBody", principal_plane="XZ", local_offset=[HELIX_RADIUS, 0.0, 0.0])
    await c("sketch_add_polygon", sketch_name=profile_name, vertices=profile_vertices)

    dimensions = ({'pitch': PITCH, 'turns': TURNS} if handed == 'right' else
                  {'pitch': PITCH, 'height': PITCH*TURNS} if op_type == 'additive' else
                  {'height': PITCH*TURNS, 'turns': TURNS})
    created = await c("sketch_helix", sketch_name=profile_name, body_name="HelixBody", feature_name=feature_name,
            operation=op_type, reference_axis="HelixBody.Origin.Z_Axis",
            handedness=handed, reversed=False, **dimensions)
    for key, value in dict(pitch=PITCH, height=PITCH*TURNS, turns=TURNS).items():
        assert created[key] == pytest.approx(value)
    helix_diag = await c("shape_diagnostics", object_name=feature_name)
    tip = await c("get_body_tip", body_name="HelixBody")
    before_section = await _section_at(c, feature_name, 1, 45, expected_corners, side, handed)
    await c("save_document")
    reopen = await c("validate_reopen")
    hierarchy = await c("freecad_inspect_document", include_geometry=True, include_placement=True, include_dependencies=True)

    profile_obj = next((o for o in hierarchy.get("objects", []) if o.get("name") == profile_name), None)
    helix_obj = next((o for o in hierarchy.get("objects", []) if o.get("name") == feature_name), None)

    helix_ps = (helix_diag.get("per_solid") or [{}])[0]
    helix_volume = float(helix_ps.get("volume", 0.0) or 0.0)
    delta = helix_volume - base_volume
    # First moment of each clipped trapezoid about the screw axis.
    i, j = (1, 2) if op_type == 'additive' else (0, 3)
    a, b = abs(profile_vertices[i]['x']), abs(profile_vertices[j]['x'])
    area = (a+b)/2
    moment = (a*a+a*b+b*b)/6
    expected_delta = math.tau * TURNS * (10*area + moment if op_type == 'additive' else -(10*area - moment))

    sections = []
    for turn in TURNS_INDEX:
        for angle_deg in ANGLES:
            if angle_deg != 0:
                sections.append(await _section_at(c, feature_name, turn, angle_deg, expected_corners, side, handed))

    findings = []
    before_points = before_section['computed']['measured_endpoints']
    after_points = sections[4]['computed']['measured_endpoints']
    def coordinates(points):
        return [(p['radial'], p['axial']) for p in points]

    if not (_match_corners(after_points, coordinates(before_points))[2]
            and _match_corners(before_points, coordinates(after_points))[2]):
        findings.append(f'{doc_id}: representative section changed on save/reopen')
    if abs(delta - expected_delta) > .001:
        findings.append(f'{doc_id}: volume {delta} versus {expected_delta}')
    helix_valid = bool(helix_diag.get("is_valid"))
    tip_name = tip.get("tip_name")
    tip_shape = tip.get("tip_shape") or {}
    tip_valid = bool(tip_shape.get("valid"))
    tip_solids = int(tip_shape.get("solids_count") or 0)
    feature_type = helix_obj.get("type_id") if helix_obj else None
    if not helix_valid:
        findings.append(f"{doc_id}: helix shape invalid")
    if not tip_valid:
        findings.append(f"{doc_id}: tip shape invalid")
    if tip_solids != 1:
        findings.append(f"{doc_id}: tip solids {tip_solids}")
    if tip_name != feature_name:
        findings.append(f"{doc_id}: tip {tip_name} != {feature_name}")
    if feature_type != f"PartDesign::{op_type.capitalize()}Helix":
        findings.append(f"{doc_id}: feature type {feature_type} not a Helix")
    if op_type == "additive" and delta <= 0:
        findings.append(f"{doc_id}: additive volume delta not positive {delta}")
    if op_type == "subtractive" and delta >= 0:
        findings.append(f"{doc_id}: subtractive volume delta not negative {delta}")
    if not reopen.get("all_passed"):
        findings.append(f"{doc_id}: reopen failed")
    if profile_obj is None or profile_obj.get("body_membership") != "HelixBody":
        findings.append(f"{doc_id}: profile not in HelixBody: {profile_obj}")
    if helix_obj is None or helix_obj.get("body_membership") != "HelixBody":
        findings.append(f"{doc_id}: helix not in HelixBody: {helix_obj}")
    # Verify dependencies reference the profile and axis.
    helix_deps = helix_obj.get("depends_on", []) if helix_obj else []
    if profile_name not in helix_deps:
        findings.append(f"{doc_id}: helix does not depend on profile {profile_name}")
    if 'Z_Axis' not in helix_deps:
        findings.append(f'{doc_id}: missing native Z axis dependency')
    orientation_failures = []
    for sec in sections:
        comp = sec.get("computed") or {}
        if not comp.get("corner_ok"):
            orientation_failures.append(sec["computed"]["label"] + ": " + str(comp["corner_detail"]))
    if orientation_failures:
        findings.extend(orientation_failures)

    print("\nCASE", doc_id, op_type, handed)
    print("  base_volume", base_volume, "helix_volume", helix_volume, "delta", delta,
          "solids", tip_solids, "tip_valid", tip_valid, "feature_type", feature_type,
          "reopen", reopen.get("all_passed"))
    print("  profile_in_body", profile_obj.get("body_membership") if profile_obj else None,
          "helix_in_body", helix_obj.get("body_membership") if helix_obj else None,
          "helix_deps", helix_deps)
    print("  sections", [(s["computed"]["label"], s["computed"]["corner_ok"], s["computed"]["corner_detail"]) for s in sections[:4]])
    print('  max corner error', max(s['computed']['corner_max_miss'] for s in sections))
    return {
        "doc_id": doc_id, "handed": handed, "op": op_type, "base_volume": base_volume,
        "base_valid": base_valid, "helix_volume": helix_volume, "delta": delta,
        "helix_valid": helix_valid, "tip_valid": tip_valid, "tip_solids": tip_solids,
        "tip_name": tip_name, "feature_type": feature_type,
        "reopen_all_passed": bool(reopen.get("all_passed")),
        "profile_in_body": profile_obj.get("body_membership") if profile_obj else None,
        "helix_in_body": helix_obj.get("body_membership") if helix_obj else None,
        "helix_deps": helix_deps, "sections": sections, "findings": findings,
    }


def test_helix_corner_controls():
    expected = ASYMMETRIC_OUTSIDE_CORNERS
    def matches(points):
        return _match_corners([dict(radial=x, axial=y) for x, y in points], expected)[2]

    assert matches(expected)
    assert not matches([(y, -x) for x, y in expected])
    assert not matches([(x, y + .02) for x, y in expected])
    assert not matches([(1.1*x, y) for x, y in expected])


@pytest.mark.parametrize('operation,hand', [('additive','right'), ('subtractive','left'),
                                           ('additive','left'), ('subtractive','right')])
def test_helix_reversed_workflow(tmp_path, operation, hand):
    async def run():
        launch = StdioServerParameters(command=sys.executable,
            args=['-c', 'from freecad_mcp.server import main; main()'], env=dict(os.environ))
        async with stdio_client(launch) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()
            doc = f'reversed_{operation}_{hand}'
            async def c(tool, **kw):
                base = dict(document_id=doc, workspace=str(tmp_path), **kw)
                reply = await session.call_tool(tool, base if tool == 'run_workflow' else {'params': base})
                assert not reply.is_error, [item.model_dump() for item in reply.content]
                return reply.structured_content or {}

            await c('create_document')
            await c('create_body', body_name='Body')
            await c('create_sketch', sketch_name='Base', body_name='Body')
            await c('sketch_add_circle', sketch_name='Base', radius=10)
            await c('sketch_pad', sketch_name='Base', pad_name='Pad', length=10)
            await c('create_sketch', sketch_name='Profile', body_name='Body', principal_plane='XZ', local_offset=[10,6,0])
            await c('sketch_add_polygon', sketch_name='Profile', vertices=ASYMMETRIC_PROFILE)
            parameters = dict(body_name='Body', sketch_name='Profile', feature_name='Sweep',
                              operation=operation, handedness=hand, reversed=True, pitch=PITCH, turns=TURNS)
            bad = await c('run_workflow', steps=[dict(operation='sketch_helix', parameters=parameters | dict(height=4))])
            assert bad['status'] == 'failed' and 'exactly two' in str(bad), bad
            result = await c('run_workflow', steps=[dict(operation='sketch_helix', parameters=parameters)])
            assert result['status'] == 'completed' or result['status'] == 'success', result
            tip = await c('get_body_tip')
            assert tip['tip_name'] == 'Sweep'
            assert tip['tip_shape']['valid'] and tip['tip_shape']['solids_count'] == 1
            add = operation == 'additive'
            expected_volume = math.pi*1000 + math.tau*TURNS*(4+13/150 if add else -4.86)
            # Observed FreeCAD/OCC volume residual is approximately 0.0013 mm³
            # for this fixture. Keep a small absolute numerical margin; section
            # geometry is independently checked to 0.001 mm.
            assert tip['tip_shape']['volume'] == pytest.approx(expected_volume, abs=.005, rel=0)
            objs = (await c('freecad_inspect_document', include_dependencies=True))['objects']
            feature = next(o for o in objs if o['name'] == 'Sweep')
            assert feature['type_id'] == f'PartDesign::{operation.capitalize()}Helix'
            assert feature['body_membership'] == 'Body' and set(feature['depends_on']) == {'Profile','Pad','Z_Axis'}
            for name, value in dict(Pitch=PITCH, Height=PITCH*TURNS, Turns=TURNS).items():
                prop = await c('custom_property_get', object_name='Sweep', property_name=name)
                assert float(prop['value'].split()[0]) == pytest.approx(value)
            corners = ASYMMETRIC_OUTSIDE_CORNERS if add else ASYMMETRIC_INSIDE_CORNERS
            worst = worst_angle = 0.
            for turn in (.002, .998, 1.002, 1.998, 2.002, 3.248, -.002, 3.252, 0., 3.25):
                phi = math.tau*turn*(-1 if hand == 'right' else 1)
                z = 6-PITCH*turn
                x,y = math.cos(phi), math.sin(phi)
                section = (await c('topology_inspection', object_name='Sweep', section_origin=[0,0,z],
                                   section_normal=[y,-x,0], section_reference=[x,y,0],
                                   section_half_plane=True))['section']
                assert section['status'] in ('intersection','coincident','ambiguous'), section['status']
                def local(p):
                    return (p['x']*x+p['y']*y-10, p['z']-z)
                edges = [(local(e['start']),local(e['end'])) for e in section['edges']]
                pts = [dict(radial=r, axial=a) for edge in edges for r,a in edge
                       if abs(r)<1.2 and -.2<a<1.2]
                if turn < 0 or turn > TURNS:
                    assert not pts, (doc,turn,pts)
                    continue
                error = max(min(math.dist(p,(q['radial'],q['axial'])) for q in pts) for p in corners)
                assert error < .001, (doc,turn,error,pts)
                worst = max(worst,error)
                if turn in (0., TURNS):
                    assert section['status'] == 'coincident', (doc,turn,section['status'])
                    print(doc,'cap',turn,math.degrees(phi)%360,z,error)
                    continue
                # The fourth (cylinder-interface) side is internal to the boolean result.
                for a,b in zip(corners,corners[1:]+corners[:1]):
                    if a[0] == b[0] == 0:
                        continue
                    matches = [(p,q) for edge in edges for p,q in (edge,edge[::-1])
                               if math.dist(p,a)<.001 and math.dist(q,b)<.001]
                    assert len(matches) == 1, (doc,turn,a,b,matches)
                    p,q = matches[0]
                    angle = math.atan2(q[1]-p[1],q[0]-p[0])-math.atan2(b[1]-a[1],b[0]-a[0])
                    worst_angle = max(worst_angle,abs(math.degrees(math.remainder(angle,math.tau))))
                assert _match_corners(pts,corners)[2], (doc,turn,pts)
            assert worst_angle < .1
            assert (await c('validate_reopen'))['all_passed']
            print(doc, 'expected/measured volume',expected_volume,tip['tip_shape']['volume'],
                  'max corner mm',worst,'max flank degrees',worst_angle)
    asyncio.run(run())


def test_helix_two_body_edits(tmp_path):
    async def run():
        launch = StdioServerParameters(command=sys.executable,
            args=['-c', 'from freecad_mcp.server import main; main()'], env=dict(os.environ))
        async with stdio_client(launch) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()

            async def c(tool, error=False, **kw):
                reply = await session.call_tool(tool, {'params': dict(
                    document_id='helix_two_body_edits', workspace=str(tmp_path), **kw)})
                assert reply.is_error == error, [x.model_dump() for x in reply.content]
                if error:
                    return str([x.model_dump() for x in reply.content])
                return reply.structured_content or {}

            def vertices(width):
                return [dict(x=x, y=y) for x, y in [(-width,0),(width,0),(width/2,1),(-width/2,1)]]

            await c('create_document')
            for suffix, op in [('A','additive'), ('B','subtractive')]:
                body, base, profile, feature = (prefix+suffix for prefix in ('Body','Base','Profile','Helix'))
                await c('create_body', body_name=body)
                await c('create_sketch', sketch_name=base, body_name=body)
                await c('sketch_add_circle', sketch_name=base, radius=10)
                await c('sketch_pad', sketch_name=base, body_name=body, pad_name='Pad'+suffix, length=10)
                await c('create_sketch', sketch_name=profile, body_name=body, principal_plane='XZ', local_offset=[10,0,0])
                await c('sketch_add_polygon', sketch_name=profile, vertices=vertices(1))
                if suffix == 'B':
                    before = {p.name:p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
                    rejection = await c('sketch_helix', error=True, body_name=body, sketch_name=profile, operation=op,
                            feature_name='Rejected', reference_axis='BodyA.Origin.Z_Axis', pitch=1.5, turns=3.25)
                    assert 'Unsupported reference axis path' in rejection
                    assert before == {p.name:p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
                await c('sketch_helix', body_name=body, sketch_name=profile, feature_name=feature,
                        operation=op, reference_axis=f'{body}.Origin.Z_Axis', pitch=1.5, turns=3.25)

            async def measure(suffix, width, pitch):
                feature = 'Helix'+suffix
                tip = await c('get_body_tip', body_name='Body'+suffix)
                assert tip['tip_name'] == feature
                shape = tip['tip_shape']
                assert shape['valid'] and shape['solids_count'] == 1
                out = suffix == 'A'
                moment = 7/24*width**2
                expected = math.pi*1000 + math.tau*TURNS*(7.5*width+moment if out else -7.5*width+moment)
                assert shape['volume'] == pytest.approx(expected, abs=.001, rel=0)
                s = 1 if out else -1
                section = await _section_at(c, feature, 1, 45, [(0,0),(s*width,0),(s*width/2,1),(0,1)], '', 'right', pitch)
                assert section['computed']['corner_ok'], section['computed']['corner_detail']
                props = {}
                for key in ('Pitch','Height','Turns'):
                    props[key] = await c('custom_property_get', object_name=feature, property_name=key)
                for key, expected_value in dict(Pitch=pitch, Height=pitch*TURNS, Turns=TURNS).items():
                    assert float(str(props[key]['value']).split()[0]) == pytest.approx(expected_value)
                print(suffix, width, pitch, expected, shape['volume'], section['computed']['corner_max_miss'], props)
                return shape['volume'], section['computed']['measured_endpoints'], props

            state = {'A':[1.,1.5], 'B':[1.,1.5]}
            baseline = {s:await measure(s,*state[s]) for s in state}
            async def inventory():
                return {o['name']:o for o in (await c('freecad_inspect_document', include_dependencies=True))['objects']}
            initial = await inventory()
            axes = []
            for s in state:
                obj = initial['Helix'+s]
                assert obj['body_membership'] == initial['Profile'+s]['body_membership'] == 'Body'+s
                assert obj['type_id'] == ('PartDesign::AdditiveHelix' if s == 'A' else 'PartDesign::SubtractiveHelix')
                assert {'Pad'+s,'Profile'+s} <= set(obj['depends_on'])
                axis, = set(obj['depends_on']) - {'Pad'+s,'Profile'+s}
                assert axis.startswith('Z_Axis')
                axes.append(axis)
            assert axes[0] != axes[1]
            print('axes', axes)
            for s in state:
                other = 'B' if s == 'A' else 'A'
                for kind in ('profile','pitch'):
                    if kind == 'profile':
                        state[s][0] = .9
                        await c('sketch_edit_polygon', sketch_name='Profile'+s, geometry_index=0, vertices=vertices(.9))
                    else:
                        state[s][1] = 1.8
                        await c('expression_set', object_name='Helix'+s, property_name='Pitch', expression='1.8 mm')
                    await c('recompute')
                    baseline[s] = await measure(s,*state[s])
                    assert await measure(other,*state[other]) == baseline[other]
                    current = await inventory()
                    assert current.keys() == initial.keys()
                    for member in ('HelixA', 'HelixB', 'ProfileA', 'ProfileB'):
                        for key in ('type_id', 'body_membership', 'depends_on'):
                            assert current[member][key] == initial[member][key]
            await c('save_document')
            assert (await c('validate_reopen'))['all_passed']
            reopened = await inventory()
            assert reopened.keys() == initial.keys()
            for s in state:
                assert await measure(s,*state[s]) == baseline[s]
                for key in ('type_id', 'body_membership', 'depends_on'):
                    assert reopened['Helix'+s][key] == initial['Helix'+s][key]

    asyncio.run(run())


@pytest.mark.skipif(
    os.environ.get("FREECAD_MCP_FREECAD_EXECUTABLE") is None,
    reason="FreeCAD executable not configured",
)
@pytest.mark.parametrize('symmetric', [False, True], ids=['asymmetric', 'symmetric'])
def test_sketch_helix_acceptance(tmp_path, symmetric):
    os.environ["HELIX_TEST_WORKSPACE"] = str(tmp_path)
    async def exercise():
        launch = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from freecad_mcp.server import main; main()"],
            env=dict(os.environ),
        )
        async with stdio_client(launch) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()
            status = await _call(session, "freecad_status")
            if not status["available"]:
                pytest.skip("FreeCAD unavailable")

            results = []
            profile = ([dict(x=x, y=y) for x, y in [(-1,0),(1,0),(.5,1),(-.5,1)]]
                       if symmetric else ASYMMETRIC_PROFILE)
            outer = [(0,0),(1,0),(.5,1),(0,1)] if symmetric else ASYMMETRIC_OUTSIDE_CORNERS
            inner = [(-1,0),(0,0),(0,1),(-.5,1)] if symmetric else ASYMMETRIC_INSIDE_CORNERS
            for handed in ("right", "left"):
                results.append(await _build_case(
                    session, f"helix_A{1 if handed == 'right' else 2}", handed, "additive",
                    profile, "Profile", f"AdditiveHelix{handed[0].upper()}", outer, "outside",
                ))
                results.append(await _build_case(
                    session, f"helix_S{1 if handed == 'right' else 2}", handed, "subtractive",
                    profile, "Profile", f"SubtractiveHelix{handed[0].upper()}", inner, "inside",
                ))

            failures = []
            for res in results:
                if res["findings"]:
                    failures.extend(res["findings"])
                for sec in res["sections"]:
                    comp = sec.get("computed") or {}
                    if not comp.get("corner_ok"):
                        failures.append(f"{res['doc_id']} {sec['computed']['label']}: {comp['corner_detail']}")
            print("HELIX_RESULT", "failures", failures, "n", len(results))
            assert not failures, failures

    asyncio.run(exercise())


@pytest.mark.skipif(
    os.environ.get("FREECAD_MCP_FREECAD_EXECUTABLE") is None,
    reason="FreeCAD executable not configured",
)
def test_sketch_helix_invalid_inputs(tmp_path):
    os.environ["HELIX_TEST_WORKSPACE"] = str(tmp_path)
    async def exercise():
        launch = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from freecad_mcp.server import main; main()"],
            env=dict(os.environ),
        )
        async with stdio_client(launch) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()
            status = await _call(session, "freecad_status")
            if not status["available"]:
                pytest.skip("FreeCAD unavailable")

            base = {"document_id": "helix_invalid", "workspace": str(tmp_path)}

            async def c(name, **kw):
                reply = await session.call_tool(name, {"params": base | kw})
                return reply.is_error, reply.structured_content or {}

            # Wrong operation value.
            err, sc = await c("sketch_helix", sketch_name="Prof", body_name="Body", feature_name="H",
                              operation="bogus", pitch=1.5, turns=3.25, handedness="right")
            assert err, "bogus operation should be rejected"

            # Not exactly two of pitch/height/turns.
            err, sc = await c("sketch_helix", sketch_name="Prof", body_name="Body", feature_name="H",
                              operation="additive", pitch=1.5, handedness="right")
            assert err, "one parameter should be rejected"
            err, sc = await c("sketch_helix", sketch_name="Prof", body_name="Body", feature_name="H",
                              operation="additive", pitch=1.5, height=10.0, turns=3.25, handedness="right")
            assert err, "three parameters should be rejected"

            # Bad handedness.
            err, sc = await c("sketch_helix", sketch_name="Prof", body_name="Body", feature_name="H",
                              operation="additive", pitch=1.5, turns=3.25, handedness="diagonal")
            assert err, "bad handedness should be rejected"

    asyncio.run(exercise())
