"""Local Spark deployment facts; static manifests never claim machine-local verification."""

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess

import psutil

ROOT = Path(__file__).resolve().parents[2]


def model_manifest(size):
    if size not in ('1.7b','4b'): raise ValueError('Expected official 1.7b or 4b import')
    return json.loads((ROOT/'models'/('manifest-4b.json' if size == '4b' else 'manifest.json')).read_bytes())


def verify_weight(path, manifest):
    path = Path(path)
    if not path.is_file() or path.stat().st_size != manifest['size']: return False
    with path.open('rb') as handle:
        return hashlib.file_digest(handle,'sha256').hexdigest() == manifest['sha256']


def runtime_cli(explicit=None):
    if explicit:
        path = Path(explicit).expanduser().resolve()
    elif platform.system() == 'Darwin' and platform.machine() == 'arm64':
        manifest = json.loads((ROOT/'models/runtime-macos.json').read_bytes())
        directory = ROOT/'runtime'/f'ollama-{manifest["version"]}'
        receipt_path = directory/'installation.json'
        if receipt_path.is_file():
            receipt = json.loads(receipt_path.read_bytes())
            if receipt['source'] != manifest: raise ValueError('Pinned runtime installation version mismatch')
            for name,target in receipt['links'].items():
                link = directory/name
                if (not link.is_symlink() or link.readlink().as_posix() != target
                        or not link.resolve().is_relative_to(directory.resolve())):
                    raise ValueError('Installed runtime library link mismatch')
            for name,checksum in receipt['files'].items():
                candidate = (directory/name).resolve()
                if not candidate.is_relative_to(directory.resolve()) or not candidate.is_file():
                    raise ValueError('Runtime installation receipt path invalid')
                with candidate.open('rb') as handle:
                    if hashlib.file_digest(handle,'sha256').hexdigest() != checksum:
                        raise ValueError('Installed runtime SHA-256 mismatch')
            path = (directory/receipt['cli']).resolve()
            if not path.is_relative_to(directory.resolve()): raise ValueError('Runtime CLI path escapes installation')
        else:
            raise ValueError('Install pinned macOS runtime: python scripts/install_model_runtime.py')
    else:
        found = shutil.which('ollama')
        if not found: raise ValueError('Install official Ollama or supply --ollama-exe')
        path = Path(found).resolve()
    if not path.is_file() or (os.name != 'nt' and not os.access(path,os.X_OK)):
        raise ValueError('Ollama executable missing or not executable')
    result = subprocess.run([str(path),'--version'],capture_output=True,text=True,timeout=15,check=False)
    if result.returncode != 0: raise ValueError(f'Ollama executable failed: {result.stderr[-1000:]}')
    return path


def resource_snapshot():
    report = {'platform':platform.platform(),'architecture':platform.machine(),
              'disk_free_bytes':shutil.disk_usage(ROOT).free}
    try:
        memory = psutil.virtual_memory(); swap = psutil.swap_memory()
        report.update(memory_total_bytes=memory.total,memory_available_bytes=memory.available,swap_used_bytes=swap.used)
    except (OSError,PermissionError):
        report.update(memory_total_bytes=None,memory_available_bytes=None,swap_used_bytes=None)
    return report


def serving_environment(port):
    if not 1024 <= port <= 65535: raise ValueError('Local port must be 1024..65535')
    environment = os.environ.copy()
    environment.update(OLLAMA_HOST=f'127.0.0.1:{port}',OLLAMA_MODELS=str(ROOT/'models/ollama'),
        OLLAMA_CONTEXT_LENGTH='4096',OLLAMA_NUM_PARALLEL='1',OLLAMA_MAX_LOADED_MODELS='1',
        OLLAMA_NO_CLOUD='1',OLLAMA_KEEP_ALIVE='10m')
    return environment
