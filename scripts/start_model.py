"""Run one foreground loopback Ollama service; verify and import official local weights.

Ctrl+C stops only the child started here. An occupied endpoint is never taken over.
macOS uses the pinned project runtime; Windows/Linux can supply --ollama-exe.
"""

import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.acquisition import write_json
from src.llm.deployment import model_manifest,verify_weight,runtime_cli,resource_snapshot,serving_environment
from src.llm.spark_client import SparkXClient


def preflight(size, executable=None):
    manifest = model_manifest(size)
    path = ROOT/'models'/manifest['file']
    verified = verify_weight(path,manifest)
    cli = None; error = ''
    try: cli = runtime_cli(executable)
    except (ValueError,OSError,subprocess.SubprocessError) as exc: error = str(exc)
    resources = resource_snapshot()
    return {'model':manifest['model_name'],'weight_path':str(path),'weight_verified':verified,
            'expected_weight_sha256':manifest['sha256'],'runtime_cli':str(cli) if cli else None,
            'runtime_error':error,'resources':resources,'ready':verified and cli is not None,
            'scope':'Deployment readiness only; no inference, factory accuracy or disconnected-network validation',
            'memory_note':'4B Q4 requires more than its 2.6GB file: context, compute buffers and concurrent vision also occupy memory'}


def serve(size, port, executable=None):
    report = preflight(size,executable)
    if not report['ready']:
        raise ValueError(json.dumps(report,ensure_ascii=False))
    environment = serving_environment(port)
    # Never attach to or stop an unrelated service that happened to occupy this port.
    with socket.socket() as probe: probe.bind(('127.0.0.1',port))
    endpoint = f'http://127.0.0.1:{port}'
    directory = ROOT/'runtime'; directory.mkdir(exist_ok=True)
    log_path = directory/f'ollama-{port}.log'
    receipt = directory/f'ollama-{port}.json'
    process = None
    with log_path.open('ab') as log:
        try:
            process = subprocess.Popen([report['runtime_cli'],'serve'],cwd=ROOT,env=environment,stdout=log,stderr=log)
            with httpx.Client(timeout=2,trust_env=False) as client:
                deadline = time.monotonic()+60
                while True:
                    if process.poll() is not None: raise RuntimeError(f'Ollama exited; inspect {log_path}')
                    try:
                        response = client.get(endpoint+'/api/version'); response.raise_for_status()
                        runtime = response.json(); break
                    except (httpx.HTTPError,ValueError):
                        if time.monotonic()>=deadline: raise RuntimeError(f'Runtime readiness timed out; inspect {log_path}')
                        time.sleep(.25)
            modelfile = ROOT/'models'/('Modelfile-4b' if size == '4b' else 'Modelfile')
            imported = subprocess.run([report['runtime_cli'],'create',report['model'],'-f',str(modelfile)],
                cwd=ROOT,env=environment,stdout=log,stderr=log,timeout=240,check=False)
            if imported.returncode: raise RuntimeError(f'Model import failed; inspect {log_path}')
            client = SparkXClient(report['model'],base_url=endpoint)
            if not client.initialize(): raise RuntimeError(client.last_error)
            active = {**report,'status':'ready','endpoint':endpoint,'child_pid':process.pid,'runtime':runtime,
                      'model_details':client.details,'started':time.time(),'log':str(log_path),
                      'settings':{k:v for k,v in environment.items() if k.startswith('OLLAMA_')}}
            write_json(receipt,active)
            print(json.dumps(active,ensure_ascii=False,indent=2),flush=True)
            print('Local Spark ready. Keep this terminal open; Ctrl+C stops this service.',flush=True)
            code = process.wait()
            if code: raise RuntimeError(f'Ollama exited with code {code}; inspect {log_path}')
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try: process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait(timeout=5)
                write_json(receipt,{**report,'status':'stopped','endpoint':endpoint,'child_pid':process.pid,'stopped':time.time()})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--size',choices=['1.7b','4b'],default='1.7b')
    parser.add_argument('--port',type=int,default=11435)
    parser.add_argument('--ollama-exe',type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    try:
        if args.check:
            result = preflight(args.size,args.ollama_exe)
            print(json.dumps(result,ensure_ascii=False,indent=2)); sys.exit(0 if result['ready'] else 1)
        serve(args.size,args.port,args.ollama_exe)
    except KeyboardInterrupt: pass
