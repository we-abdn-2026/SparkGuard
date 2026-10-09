import hashlib
import io
import json
from pathlib import Path
import tarfile

import pytest

from scripts.install_model_runtime import unpack
from src.llm import deployment
from scripts.start_model import preflight


def archive_fixture(tmp_path,link='libactual.dylib'):
    path = tmp_path/'runtime.tgz'
    with tarfile.open(path,'w:gz') as archive:
        for name,data in [('ollama',b'executable'),('libactual.dylib',b'library')]:
            member = tarfile.TarInfo(name); member.size = len(data); member.mode = 0o755
            archive.addfile(member,io.BytesIO(data))
        member = tarfile.TarInfo('libalias.dylib'); member.type = tarfile.SYMTYPE; member.linkname = link
        archive.addfile(member)
    manifest = {'size':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    return path,manifest


def test_pinned_runtime_unpacks_only_verified_bytes_and_contained_libraries(tmp_path):
    path,manifest = archive_fixture(tmp_path)
    output = tmp_path/'installed'
    executable = unpack(path,output,manifest)
    assert executable.read_bytes() == b'executable'
    assert (output/'libalias.dylib').is_symlink()
    assert (output/'libalias.dylib').read_bytes() == b'library'
    receipt = json.loads((output/'installation.json').read_bytes())
    assert receipt['links'] == {'libalias.dylib':'libactual.dylib'}
    with pytest.raises(ValueError,match='exists'): unpack(path,output,manifest)
    manifest['sha256'] = 'bad'
    with pytest.raises(ValueError,match='SHA'): unpack(path,tmp_path/'bad',manifest)
    assert not (tmp_path/'bad').exists()


@pytest.mark.parametrize('link',['/private/escape','../escape','missing-library.dylib'])
def test_runtime_rejects_library_escape_and_cleans_partial_install(tmp_path,link):
    path,manifest = archive_fixture(tmp_path,link)
    with pytest.raises(ValueError,match='link'): unpack(path,tmp_path/'bad',manifest)
    assert not (tmp_path/'bad').exists() and not list(tmp_path.glob('.ollama-install-*'))


def test_local_preflight_uses_bytes_instead_of_static_verified_flag(tmp_path,monkeypatch):
    root = tmp_path/'project'; (root/'models').mkdir(parents=True)
    data = b'official fixture bytes'
    manifest = {'file':'weights.gguf','size':len(data),'sha256':hashlib.sha256(data).hexdigest(),
                'model_name':'spark-drift:4b-q4','verified':True}
    (root/'models/manifest-4b.json').write_text(json.dumps(manifest))
    monkeypatch.setattr(deployment,'ROOT',root)
    monkeypatch.setattr('scripts.start_model.ROOT',root)
    monkeypatch.setattr('scripts.start_model.runtime_cli',lambda executable:Path('/fixture/ollama'))
    missing = preflight('4b')
    assert not missing['ready'] and not missing['weight_verified']
    (root/'models/weights.gguf').write_bytes(data)
    assert preflight('4b')['ready']
    (root/'models/weights.gguf').write_bytes(b'x'*len(data))
    assert not preflight('4b')['weight_verified']
    with pytest.raises(ValueError): deployment.model_manifest('other')


def test_serving_environment_keeps_other_process_settings_private(monkeypatch):
    monkeypatch.setenv('OLLAMA_HOST','0.0.0.0:1234')
    environment = deployment.serving_environment(11435)
    assert environment['OLLAMA_HOST'] == '127.0.0.1:11435'
    assert environment['OLLAMA_NO_CLOUD'] == '1'
    assert environment['OLLAMA_NUM_PARALLEL'] == environment['OLLAMA_MAX_LOADED_MODELS'] == '1'
    assert environment['OLLAMA_CONTEXT_LENGTH'] == '4096'
    import os
    assert os.environ['OLLAMA_HOST'] == '0.0.0.0:1234'
    with pytest.raises(ValueError): deployment.serving_environment(80)


def test_launcher_refuses_occupied_port_without_starting_a_process(monkeypatch):
    import socket
    from scripts import start_model
    monkeypatch.setattr(start_model, 'preflight', lambda *a: {'ready': True})
    def unexpected(*a, **kw): raise AssertionError('Existing service must never be taken over')
    monkeypatch.setattr(start_model.subprocess, 'Popen', unexpected)
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', 0)); occupied.listen()
        with pytest.raises(OSError): start_model.serve('4b', occupied.getsockname()[1])


def test_inference_failure_never_reuses_previous_raw_answer():
    import httpx
    from src.llm.spark_client import SparkXClient
    client = SparkXClient(); client._initialized = True
    client.details = {'family': 'spark2_5'}
    client.last_response = 'prior valid answer'
    client.last_metrics = {'output_tokens': 123}
    def fail(*a, **kw): raise httpx.ConnectError('transport failure fixture')
    client._request = fail
    with pytest.raises(RuntimeError, match='transport failure'): client.generate('new request')
    assert client.last_response == '' and 'output_tokens' not in client.last_metrics
    assert client.last_metrics['error'] and client.last_metrics['elapsed_ms'] >= 0
