"""Initialize a personal administrator. Password is read privately, never printed."""
import argparse
import getpass
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.remote_identity import IdentityStore, UserDraft


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--accounts', type=Path, required=True)
    parser.add_argument('--username', required=True)
    parser.add_argument('--password-file', type=Path)
    args = parser.parse_args()
    password = args.password_file.read_text().strip() if args.password_file else getpass.getpass('管理员密码（至少 12 字符）: ')
    IdentityStore(args.accounts).save_user(UserDraft(username=args.username, password=password, role='admin'), bootstrap=True)
    print('个人管理员已初始化；浏览器使用账号登录，服务密钥仅用于边缘通信。')


if __name__ == '__main__': main()
