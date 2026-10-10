"""Create deployment access keys without printing or overwriting credentials."""
import argparse
import os
from pathlib import Path
import secrets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('deploy/secrets'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    for name in ('gateway', 'edge-a', 'edge-b'):
        with os.fdopen(os.open(args.output / f'{name}.key', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as file:
            file.write(secrets.token_urlsafe(48) + '\n')
    print(f'访问密钥已写入 {args.output}，未显示内容。请通过受信任渠道提供集中入口密钥。')


if __name__ == '__main__':
    main()
