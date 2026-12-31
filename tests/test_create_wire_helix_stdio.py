import asyncio
import os
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_helix_creation_and_rejection_over_stdio(tmp_path):
    async def exercise():
        launch = StdioServerParameters(
            command=sys.executable,
            args=['-c', 'from freecad_mcp.server import main; main()'],
            env=dict(os.environ),
        )
        async with stdio_client(launch) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = await session.list_tools()
                schema = next(tool for tool in tools.tools if tool.name == 'create_wire').model_dump(by_alias=True)
                assert 'Incompatible with nonempty points' in str(schema)

                async def call(name, arguments, *, error=False):
                    result = await session.call_tool(name, arguments)
                    payload = result.model_dump(by_alias=True)
                    assert payload.get('isError', payload.get('is_error', False)) == error, payload
                    return payload.get('structuredContent', payload.get('structured_content'))

                base = dict(document_id='helix_validation', workspace=str(tmp_path))
                status = await call('freecad_status', {})
                if not status['available']:
                    pytest.skip('FreeCAD unavailable')
                await call('create_document', {'params': base})
                params = dict(wire_name='Probe', helix=dict(radius=5, pitch=1.5, turns=2.5))
                probe = await call('create_wire', {'params': base | params})
                assert probe['shape_type'] == 'Wire'
                assert probe['bounding_box']['z_length'] == pytest.approx(3.75)
                workflow = await call('run_workflow', base | {'steps': [
                    dict(operation='create_wire', parameters=params | {'wire_name': 'WorkflowProbe'})
                ]})
                assert workflow['completed_steps'] == 1, workflow
                assert workflow['steps'][0]['result']['edge_count'] == 1
                start = dict(x=0, y=0, z=0)
                end = dict(x=2, y=0, z=0)
                for name, mode in (('Points', {'points': [start, end]}),
                                   ('Segments', {'segments': [dict(type='line', start=start, end=end)]})):
                    wire = await call('create_wire', {'params': base | mode | {'wire_name': name}})
                    assert wire['bounding_box']['x_length'] == pytest.approx(2)
                before = await call('list_objects', {'params': base})
                await call('create_wire', {'params': base | dict(wire_name='ClosedPoints', closed=True,
                           points=[start, end, dict(x=0, y=2, z=0)])})
                closed = await call('shape_diagnostics', {'params': base | {'object_name': 'ClosedPoints'}})
                assert closed['is_valid'] and closed['edge_count'] == 3
                before = await call('list_objects', {'params': base})
                state = await call('get_model_state', base)
                for conflict in ({'points': [{'x': 0, 'y': 0, 'z': 0}]}, {'segments': []}, {'closed': True},
                                 {'helix': {'radius': 5, 'pitch': 0, 'turns': 2.5}}):
                    await call('create_wire', {'params': base | params | {'wire_name': 'Rejected'} | conflict}, error=True)
                rejected = await call('run_workflow', base | {'steps': [dict(operation='create_wire',
                    parameters=params | dict(wire_name='Rejected', points=[start, end]))]})
                assert rejected['completed_steps'] == 0 and 'mutually exclusive' in str(rejected['steps'])
                assert await call('list_objects', {'params': base}) == before
                assert (await call('get_model_state', base))['artifact_ref'] == state['artifact_ref']
                diagnostics = await call('shape_diagnostics', {'params': base | {'object_name': 'Probe'}})
                assert diagnostics['is_valid'] and diagnostics['edge_count'] > 0
                closed_args = base | dict(object_name='ClosedPoints')
                before_inspect = await call('list_objects', {'params': base})
                before_state = await call('get_model_state', base)
                triangle = await call('topology_inspection', {'params': closed_args | dict(sample_count=2)})
                assert triangle['wire_length'] == pytest.approx(4 + 8**0.5)
                assert [s['edge_index'] for s in triangle['samples']] == [0, 0, 1, 1, 2, 2]
                for edge, following in zip(triangle['edges'], triangle['edges'][1:] + triangle['edges'][:1]):
                    assert edge['end'] == pytest.approx(following['start'])
                assert await call('list_objects', {'params': base}) == before_inspect
                for bad in (dict(sample_count=130), dict(sample_count=2, sample_edge_index=3),
                            dict(sample_edge_index=0)):
                    await call('topology_inspection', {'params': closed_args | bad}, error=True)
                selected = await call('topology_inspection', {'params': closed_args | dict(sample_count=129, sample_edge_index=2)})
                assert len(selected['samples']) == 129
                assert {s['edge_index'] for s in selected['samples']} == {2}
                after_state = await call('get_model_state', base)
                assert after_state['artifact_ref'] == before_state['artifact_ref']
                assert after_state.get('hierarchy') == before_state.get('hierarchy')
                measured = await call('topology_inspection', {'params': base | {
                    'object_name': 'Probe', 'sample_count': 65}})
                import math
                assert measured['wire_length'] == pytest.approx(2.5 * math.hypot(math.tau * 5, 1.5), abs=0.001)
                previous = None
                phase = 0.0
                for sample in measured['samples']:
                    x, y, z = (sample['point'][key] for key in 'xyz')
                    assert math.hypot(x, y) == pytest.approx(5, abs=0.001)
                    angle = math.atan2(y, x)
                    if previous is not None:
                        step = math.remainder(angle - previous, math.tau)
                        assert step > 0
                        phase += step
                    previous = angle
                    assert z == pytest.approx(phase * 1.5 / math.tau, abs=0.001)
                assert phase == pytest.approx(2.5 * math.tau, abs=0.001)
                for name, dims, hand, origin, axis, radial in (
                    ('Left', dict(pitch=1.5, height=3.375), -1, (0, 0, 0), (0, 0, 1), (1, 0, 0)),
                    ('Tilted', dict(height=3.375, turns=2.25), 1, (2, 3, 4), (0, 1, 0), (0, 0, 1)),
                ):
                    frame = dict(origin=dict(zip('xyz', origin)), axis=dict(zip('xyz', axis)),
                                 start_direction=dict(zip('xyz', radial)))
                    await call('create_wire', {'params': base | dict(wire_name=name, helix=dict(
                        radius=5, handedness='left' if hand < 0 else 'right', **dims, **frame))})
                    geometry = await call('topology_inspection', {'params': base | dict(object_name=name, sample_count=65)})
                    assert geometry['wire_length'] == pytest.approx(2.25 * math.hypot(math.tau * 5, 1.5), abs=0.001)
                    angles = []
                    for sample in geometry['samples']:
                        x, y, z = (sample['point'][k] - o for k, o in zip('xyz', origin))
                        tx, ty, tz = (sample['tangent'][k] for k in 'xyz')
                        a, b, h = (x, y, z) if name == 'Left' else (z, x, y)
                        ta, tb, th = (tx, ty, tz) if name == 'Left' else (tz, tx, ty)
                        theta = math.atan2(b, a)
                        angles.append(theta if not angles else angles[-1] + math.remainder(theta - angles[-1], math.tau))
                        assert math.hypot(a, b) == pytest.approx(5, abs=0.001)
                        assert h == pytest.approx(hand * angles[-1] * 1.5 / math.tau, abs=0.001)
                        norm = math.hypot(5, 1.5 / math.tau)
                        expected = (-hand * b / norm, hand * a / norm, 1.5 / math.tau / norm)
                        assert (ta, tb, th) == pytest.approx(expected, abs=0.001)
                    assert angles[0] == pytest.approx(0, abs=0.001)
                    assert angles[-1] == pytest.approx(hand * 2.25 * math.tau, abs=0.001)
                    assert h == pytest.approx(3.375, abs=0.001)
                reopen = await call('validate_reopen', {'params': base})
                assert reopen['all_passed'], reopen
                assert await call('topology_inspection', {'params': base | {
                    'object_name': 'Probe', 'sample_count': 65}}) == measured

    asyncio.run(exercise())
