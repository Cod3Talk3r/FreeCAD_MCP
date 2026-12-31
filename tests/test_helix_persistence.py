import os

import pytest

from freecad_mcp.freecad_bridge import workspace


@pytest.mark.parametrize('fault', ['save', 'metadata', 'publish', 'after_publish', 'recovery'])
def test_document_pair_rollback(tmp_path, monkeypatch, fault):
    artifact = tmp_path / 'model.fcstd'
    sidecar = tmp_path / 'model.json'
    artifact.write_bytes(b'old model')
    sidecar.write_bytes(b'{"revision": 4}')
    replace = os.replace

    def writer(path):
        path.write_bytes(b'new model')
        if fault == 'save':
            raise OSError('injected save failure')

    def replace_injected(source, target):
        if fault == 'recovery' and source.name.endswith('.restore'):
            raise OSError('injected recovery failure')
        if target == sidecar and source.name == 'new.json':
            if fault == 'after_publish':
                replace(source, target)
            if fault in ('publish', 'after_publish', 'recovery'):
                raise OSError('injected publish failure')
        replace(source, target)

    def metadata_failure(*args):
        raise OSError('injected metadata failure')

    if fault == 'metadata':
        monkeypatch.setattr(workspace, 'write_meta', metadata_failure)
    monkeypatch.setattr(workspace.os, 'replace', replace_injected)
    with pytest.raises((OSError, RuntimeError), match='injected') as failure:
        workspace.save_document_pair(artifact, sidecar, writer, {'revision': 5})
    assert sidecar.read_bytes() == b'{"revision": 4}'
    backups = list(tmp_path.glob('.document-save-*'))
    if fault == 'recovery':
        assert 'rollback failed' in str(failure.value)
        assert (backups[0] / 'original.fcstd').read_bytes() == b'old model'
    else:
        assert artifact.read_bytes() == b'old model'
        assert not backups
