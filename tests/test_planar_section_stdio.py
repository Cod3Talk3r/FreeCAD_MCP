import asyncio
import math
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_analytical_sections(tmp_path):
    async def exercise():
        launch = StdioServerParameters(command=sys.executable, env=dict(os.environ),
                                       args=['-c', 'from freecad_mcp.server import main; main()'])
        async with stdio_client(launch) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()
            base = dict(document_id='section_acceptance', workspace=str(tmp_path))

            async def call(name, error=False, **kwargs):
                reply = await session.call_tool(name, {'params': base | kwargs})
                assert reply.is_error == error, reply
                return reply.structured_content or {}

            async def section(name, origin, normal, ref, half=False):
                reply = await call('topology_inspection', object_name=name, section_origin=origin,
                                   section_normal=normal, section_reference=ref,
                                   section_sample_count=17, section_half_plane=half)
                return reply['section']

            await call('create_document')
            await call('create_box', object_name='Box', length=10, width=20, height=30)
            await call('create_cylinder', object_name='Cylinder', radius=5, height=30)
            await call('create_cylinder', object_name='Bore', radius=2, height=32, z=-1)
            await call('boolean_cut', base_object='Cylinder', tool_object='Bore', result_name='Hollow')
            await call('create_box', object_name='Step', length=5, width=5, height=30, x=9)
            await call('boolean_fuse', base_object='Box', tool_object='Step', result_name='Asymmetric')
            await call('create_box', object_name='Remote', length=4, width=6, height=30, x=40)
            await call('boolean_fuse', base_object='Box', tool_object='Remote', result_name='Separate')
            await call('create_box', object_name='Rotated', length=10, width=20, height=30)
            await call('set_placement', object_name='Rotated', x=40, y=50, z=2,
                       rotation_axis=[0, 0, 1], rotation_angle_deg=90)
            await call('create_box', object_name='Excluded', x=-20, length=5, width=5, height=15)
            await call('boolean_fuse', base_object='Cylinder', tool_object='Excluded', result_name='Mixed')
            await call('create_body', body_name='EmptyBody')
            for count in (32, 257):
                await call('create_sketch', sketch_name=f'Polygon{count}')
                await call('sketch_add_polygon', sketch_name=f'Polygon{count}', vertices=[
                    dict(x=10*math.cos(2*math.pi*i/count), y=10*math.sin(2*math.pi*i/count))
                    for i in range(count)])
                await call('sketch_pad', sketch_name=f'Polygon{count}', pad_name=f'Pad{count}',
                           body_name=f'Body{count}', length=5)
            before = await call('freecad_inspect_document', include_geometry=True,
                                include_placement=True, include_dependencies=True)
            def persisted():
                return {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}

            before_files = persisted()
            z, x, y = [0, 0, 1], [1, 0, 0], [0, 1, 0]
            ellipse_length = 4 * math.pi / 2 / 4096 * sum(
                math.hypot(5 * math.sqrt(2) * math.sin((i + .5) * math.pi / 8192),
                           5 * math.cos((i + .5) * math.pi / 8192)) for i in range(4096))
            cases = [
                ('A', 'Box', [0, 0, 15], z, x, 60, 1, 'intersection'),
                ('A-axial', 'Box', [5, 0, 0], x, y, 100, 1, 'intersection'),
                ('B', 'Cylinder', [0, 0, 15], z, x, 10 * math.pi, 1, 'intersection'),
                ('C', 'Cylinder', [0, 0, 0], y, x, 80, 1, 'intersection'),
                ('D', 'Cylinder', [0, 0, 15], [1, 0, 1], [1, 1, 1], ellipse_length, 1, 'intersection'),
                ('E', 'Hollow', [0, 0, 15], z, x, 14 * math.pi, 2, 'intersection'),
                ('F', 'Asymmetric', [0, 0, 15], z, x, 68, 1, 'intersection'),
                ('G', 'Separate', [0, 0, 15], z, x, 80, 2, 'intersection'),
                ('H', 'Cylinder', [0, 0, 40], z, x, 0, 0, 'empty'),
                ('I', 'Cylinder', [5, 0, 0], x, y, 30, 1, 'tangential'),
                ('J', 'Box', [0, 0, 30], z, x, 60, 1, 'coincident'),
                ('K', 'Rotated', [40, 50, 17], z, y, 60, 1, 'intersection'),
                ('L', 'Cylinder', [0, 0, 0], y, x, 40, 1, 'intersection'),
            ]
            failures = []
            results = {}
            for label, name, origin, normal, ref, length, count, status in cases:
                measured = await section(name, origin, normal, ref, label == 'L')
                results[label] = measured
                def xyz(value):
                    return tuple(value[k] for k in 'xyz') if isinstance(value, dict) else tuple(value)

                u, v, n = (xyz(measured[key]) for key in ('reference', 'binormal', 'normal'))
                def dot(a, b):
                    return sum(x*y for x, y in zip(a, b))

                assert max(abs(dot(a, b) - (i == j)) for i, a in enumerate((u, v, n))
                           for j, b in enumerate((u, v, n))) < 1e-12
                assert math.dist(n, tuple(u[i-2]*v[i-1]-u[i-1]*v[i-2] for i in range(3))) < 1e-12
                edges = measured['edges']
                assert sorted(i for c in measured['components'] for i in c['edge_indices']) == list(range(len(edges)))
                assert len(measured['samples']) == 17 * len(edges)
                for component in measured['components']:
                    chain = [edges[i] for i in component['edge_indices']]
                    following = chain[1:] + (chain[:1] if component['closed'] else [])
                    for a, b in zip(chain, following):
                        assert math.dist(xyz(a['end']), xyz(b['start'])) < 1e-6
                deviation = max(abs(measured.get('total_length', math.inf) - length),
                                measured.get('max_sample_plane_residual_mm') or 0)
                if label == 'K':
                    expected = [(a, b, 17) for a in (20, 40) for b in (50, 60)]
                    actual = [xyz(e['start']) for e in edges]
                    deviation = max(deviation, max(min(math.dist(p, q) for q in actual) for p in expected))
                for sample in measured['samples']:
                    world = xyz(sample['point_world'])
                    px, py, _ = world
                    rel = tuple(p-o for p, o in zip(world, origin))
                    s, t = sample['point_local']
                    deviation = max(deviation, math.dist((s, t), (dot(rel, u), dot(rel, v))),
                                    math.dist(world, tuple(o+s*a+t*b for o, a, b in zip(origin, u, v))))
                    if label in ('B', 'D', 'E'):
                        radii = (2, 5) if label == 'E' else (5,)
                        deviation = max(deviation, min(abs(math.hypot(px, py)-r) for r in radii))
                    if label == 'L':
                        deviation = max(deviation, max(0, -px))
                    tangent = sample['tangent_world']
                    assert abs(math.hypot(*(tangent[axis] for axis in 'xyz')) - 1) <= 1e-9
                    edge = edges[sample['edge_index']]
                    if edge['sample_chord_deviation_bound_mm'] == 0:
                        assert dot(xyz(tangent), tuple(b-a for a, b in zip(xyz(edge['start']), xyz(edge['end'])))) > 0
                closed = label not in ('I', 'L')
                ok = (measured['status'] == status and measured.get('component_count') == count
                      and deviation <= .001 and all(c['closed'] == closed for c in measured['components']))
                print(label, name, origin, normal, ref, length, count, measured.get('total_length'),
                      measured.get('component_count'), measured['status'], deviation, 'PASS' if ok else 'FAIL')
                if not ok:
                    failures.append(label)
            await call('topology_inspection', error=True, object_name='Box',
                       section_origin=[0, 0, 0], section_normal=[0, 0, 0])
            await call('topology_inspection', error=True, object_name='Box', section_origin=[0, 0, 15],
                       section_normal=z, section_sample_count=130)
            mixed = await section('Mixed', [0, 0, 15], z, x, True)
            assert mixed['status'] == 'intersection' and mixed['component_count'] == 1
            assert abs(mixed['total_length'] - 5*math.pi) < 1e-9
            missing = await section('EmptyBody', [0, 0, 15], z, x)
            assert missing['status'] == 'failed' and missing.get('stage') in ('shape', 'intersection')
            for name, count, samples in [('Pad32', 32, 129), ('Pad257', 257, 0)]:
                limited = (await call('topology_inspection', object_name=name, section_origin=[0, 0, 2],
                                      section_normal=z, section_sample_count=samples))['section']
                assert limited['status'] == 'incomplete' and limited['curve_count'] == count
                assert not {'edges', 'samples', 'total_length'} & limited.keys()
            for samples in (17, 129):
                circle = (await call('topology_inspection', object_name='Cylinder', section_origin=[0, 0, 15],
                                     section_normal=z, section_sample_count=samples))['section']
                bound = circle['edges'][0]['sample_chord_deviation_bound_mm']
                assert abs(bound - 10*math.sin(math.pi/(2*(samples-1)))**2) < 1e-12
                assert bound > .001  # Radius 5 cannot meet the target by chords at the cap.
                print('radius-5 chord bound', samples, bound)
            hollow = (await call('topology_inspection', object_name='Hollow', section_origin=[0, 0, 15],
                                 section_normal=z, section_sample_count=129))['section']
            assert min(e['sample_chord_deviation_bound_mm'] for e in hollow['edges']) < .001
            assert hollow['measurement_uncertainty_mm'] is None
            assert await call('freecad_inspect_document', include_geometry=True,
                              include_placement=True, include_dependencies=True) == before
            assert persisted() == before_files
            await call('save_document')
            reopened = await call('validate_reopen')
            print('reopen', reopened)
            assert reopened['all_passed']
            assert await section('Cylinder', [0, 0, 15], z, x) == results['B']
            assert not failures, failures

    asyncio.run(exercise())
