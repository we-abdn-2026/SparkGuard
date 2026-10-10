"""Prepare Python dependencies and the frontend, with explicit offline inputs."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]


def node_version(value):
    try: return tuple(int(part) for part in value.strip().removeprefix('v').split('.')[:3])
    except ValueError: return (0, 0, 0)


def environment(root=ROOT):
    npm, node = shutil.which('npm'), shutil.which('node')
    observed = subprocess.check_output([node, '--version'], text=True).strip() if node else ''
    return {'python': sys.version.split()[0], 'python_supported': sys.version_info[:2] == (3, 12),
            'node': observed or None, 'node_supported': node_version(observed) >= (22, 12, 0), 'npm': npm,
            'frontend_built': (root/'frontend/dist/index.html').is_file(),
            'virtual_environment': (root/'.venv'/('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')).is_file()}


def prepare(args, root=ROOT):
    info = environment(root)
    if not info['python_supported']: raise ValueError('请使用 Python 3.12 执行准备命令。')
    if not info['node_supported'] or not info['npm']: raise ValueError('首次构建需要 Node.js 22.12+ 和 npm。')
    if args.offline and (not args.wheelhouse or not args.npm_cache):
        raise ValueError('离线准备必须指定 --wheelhouse 和 --npm-cache；模型文件另行准备。')
    if args.wheelhouse and not args.wheelhouse.is_dir(): raise ValueError('Python 离线包目录不存在。')
    if args.offline and not args.npm_cache.is_dir(): raise ValueError('npm 缓存目录不存在。')
    target = root/'.venv'
    python = target/('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    if not python.exists(): venv.EnvBuilder(with_pip=True).create(target)
    actual = subprocess.check_output([str(python), '-c', 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")'], text=True).strip()
    if actual != '3.12': raise ValueError('现有 .venv 不是 Python 3.12，已保留；请换用独立项目目录准备。')
    pip = [str(python), '-m', 'pip', 'install']
    if args.offline: pip += ['--no-index', '--find-links', str(args.wheelhouse.resolve())]
    elif args.wheelhouse: pip += ['--find-links', str(args.wheelhouse.resolve())]
    subprocess.run([*pip, '-r', 'requirements-vision.txt' if args.vision else 'requirements-lock.txt'], cwd=root, check=True)
    subprocess.run([str(python), '-m', 'pip', 'check'], cwd=root, check=True)
    npm = [info['npm'], 'ci', '--prefix', 'frontend', '--no-audit', '--no-fund']
    if args.npm_cache: npm += ['--cache', str(args.npm_cache.resolve())]
    if args.offline: npm += ['--offline']
    subprocess.run(npm, cwd=root, check=True)
    subprocess.run([info['npm'], 'run', 'build', '--prefix', 'frontend'], cwd=root, check=True)
    print('工作台准备完成。启动：' + str(python) + ' scripts/workstation.py start')
    print('模型为可选能力；在本地模型页准备并核验。准备流程没有执行推理或效果评估。')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--wheelhouse', type=Path)
    parser.add_argument('--npm-cache', type=Path)
    parser.add_argument('--vision', action='store_true')
    args = parser.parse_args()
    if args.check:
        print(json.dumps(environment(), ensure_ascii=False, indent=2)); return 0
    try: prepare(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr); return 1
    return 0


if __name__ == '__main__': raise SystemExit(main())
