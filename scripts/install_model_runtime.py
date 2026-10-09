"""Install a pinned official macOS Ollama CLI inside ignored runtime/, without a global installer."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path, PurePosixPath
import platform
import shutil
import sys
import tarfile
import tempfile

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.acquisition import write_json


def fetch_chunk(start, manifest, cache):
    size = min(1024**2,manifest['size']-start)
    path = cache/f'{start}-{size}.bin'
    checksum = path.with_suffix('.sha256')
    if path.is_file() and checksum.is_file() and path.stat().st_size == size:
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() == checksum.read_text().strip(): return path
    for attempt in range(3):
        try:
            with httpx.Client(timeout=60,follow_redirects=True) as client:
                response = client.get(manifest['url'],headers={'Range':f'bytes={start}-{start+size-1}'})
                response.raise_for_status()
            if (response.status_code != 206 or response.headers.get('content-range') != f'bytes {start}-{start+size-1}/{manifest["size"]}'
                    or len(response.content) != size):
                raise ValueError('Official runtime HTTP range mismatch')
            with tempfile.NamedTemporaryFile(prefix='.chunk-',dir=cache,delete=False) as handle:
                handle.write(response.content); temporary = Path(handle.name)
            try: temporary.replace(path)
            finally: temporary.unlink(missing_ok=True)
            checksum.write_text(hashlib.sha256(response.content).hexdigest())
            return path
        except httpx.HTTPError:
            if attempt == 2: raise


def unpack(archive_path, output, manifest):
    if output.exists(): raise ValueError('Runtime installation exists; preserve it')
    if archive_path.stat().st_size != manifest['size']:
        raise ValueError('Official runtime archive size mismatch')
    with archive_path.open('rb') as handle:
        if hashlib.file_digest(handle,'sha256').hexdigest() != manifest['sha256']:
            raise ValueError('Official runtime archive SHA-256 mismatch')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.ollama-install-',dir=output.parent) as temporary, tarfile.open(archive_path,'r:gz') as archive:
        root = Path(temporary)/'runtime'; root.mkdir()
        members = archive.getmembers()
        if len(members)>2000 or sum(m.size for m in members)>1024**3:
            raise ValueError('Runtime expanded resource limit')
        names = set()
        links = []
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts or '\\' in member.name or member.name in names:
                raise ValueError('Unsafe or duplicate runtime member')
            names.add(member.name)
            if not path.parts: continue
            destination = root.joinpath(*path.parts)
            if member.isdir(): destination.mkdir(parents=True,exist_ok=True)
            elif member.isfile():
                destination.parent.mkdir(parents=True,exist_ok=True)
                with destination.open('wb') as target:
                    shutil.copyfileobj(archive.extractfile(member),target)
                destination.chmod(member.mode & 0o755)
            elif member.issym():
                target = PurePosixPath(member.linkname)
                if target.is_absolute() or '..' in target.parts or '\\' in member.linkname:
                    raise ValueError('Unsafe runtime link')
                links.append((destination,member.linkname))
            else:
                raise ValueError('Runtime archive special entries are unsupported')
        for destination,target in links:
            destination.parent.mkdir(parents=True,exist_ok=True)
            destination.symlink_to(target)
        for destination,_ in links:
            if not destination.resolve().is_relative_to(root.resolve()) or not destination.is_file():
                raise ValueError('Runtime link escapes installation or has no regular target')
        candidates = list(root.rglob('ollama'))
        candidates = [p for p in candidates if p.is_file()]
        if len(candidates) != 1: raise ValueError('Expected one official Ollama CLI')
        cli = candidates[0].relative_to(root).as_posix()
        write_json(root/'installation.json',{'source':manifest,'cli':cli,
            'files':{p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in root.rglob('*') if p.is_file() and not p.is_symlink()},
            'links':{p.relative_to(root).as_posix():target for p,target in links}})
        if output.exists(): raise ValueError('Runtime output appeared during installation')
        root.rename(output)
    return output/cli


def install(workers=8):
    manifest = json.loads((ROOT/'models/runtime-macos.json').read_bytes())
    if platform.system() != manifest['platform'] or platform.machine() != manifest['architecture']:
        raise ValueError('This pinned installer supports macOS arm64; install the official runtime for other systems')
    output = ROOT/'runtime'/f'ollama-{manifest["version"]}'
    if output.exists():
        receipt = json.loads((output/'installation.json').read_bytes())
        if receipt['source'] != manifest or any(hashlib.sha256((output/p).read_bytes()).hexdigest() != sha for p,sha in receipt['files'].items()):
            raise ValueError('Installed runtime digest mismatch')
        if any(not (output/p).is_symlink() or (output/p).readlink().as_posix() != target for p,target in receipt['links'].items()):
            raise ValueError('Installed runtime link mismatch')
        return output/receipt['cli']
    cache = ROOT/'runtime/downloads'/manifest['sha256']; cache.mkdir(parents=True,exist_ok=True)
    archive_path = cache/'ollama-darwin.tgz'
    if not 1 <= workers <= 16: raise ValueError('Expected 1..16 download workers')
    if not archive_path.exists():
        with ThreadPoolExecutor(max_workers=workers) as pool:
            paths = list(pool.map(lambda start:fetch_chunk(start,manifest,cache),range(0,manifest['size'],1024**2)))
        temporary = archive_path.with_suffix('.part')
        try:
            with temporary.open('wb') as target:
                for path in paths:
                    data = path.read_bytes()
                    if hashlib.sha256(data).hexdigest() != path.with_suffix('.sha256').read_text().strip():
                        raise ValueError('Runtime cache changed during assembly')
                    target.write(data)
            temporary.replace(archive_path)
        finally: temporary.unlink(missing_ok=True)
    return unpack(archive_path,output,manifest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers',type=int,default=8)
    args = parser.parse_args(); print(install(args.workers))
