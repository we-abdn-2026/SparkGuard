"""Protected online snapshots of gateway inventory, accounts and maintenance history."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import time
from zipfile import ZipFile, ZIP_STORED, BadZipFile

from src.app_runtime import write_receipt
from src.protocol import PRODUCT_VERSION, PROTOCOL_VERSION

FORMAT = 'spark-fleet-backup-v1'
MAX_BYTES = 256 * 1024**2
ALLOWED = {'fleet.sqlite', 'accounts.sqlite'}


def inspect_database(path, kind):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('运维数据库完整性检查失败')
        required = {'inventory','inventory_meta','fleet_jobs'} if kind=='fleet' else {'users','access_audit'}
        tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required <= tables: raise ValueError('运维数据库结构不兼容')
        if kind=='fleet':
            from src.fleet_registry import StationDraft
            for row in db.execute('SELECT id,name,endpoint,key,enabled,revision FROM inventory'):
                StationDraft(**dict(zip(('id','name','endpoint','key','enabled','revision'),row)))
            if db.execute('SELECT COUNT(*) FROM inventory').fetchone()[0]>32: raise ValueError('工位数超过上限')
            for row in db.execute('SELECT id,station_id,status,record FROM fleet_jobs'):
                record=json.loads(row[3])
                if (record.get('id'),record.get('station_id'),record.get('status'))!=tuple(row[:3]):
                    raise ValueError('维护记录身份不一致')
            if 'fleet_releases' in tables:
                for row in db.execute('SELECT id,record FROM fleet_releases'):
                    record=json.loads(row[1])
                    if record.get('id')!=row[0] or not isinstance(record.get('stages'),list): raise ValueError('发布记录身份不一致')
        else:
            if not db.execute("SELECT 1 FROM users WHERE enabled=1 AND role='admin'").fetchone():
                raise ValueError('账号库缺少启用管理员')


def snapshot(source, target):
    deadline=time.monotonic()+60
    def progress(*args):
        if time.monotonic()>deadline: raise RuntimeError('运维数据库快照超时')
    with closing(sqlite3.connect(Path(source).resolve().as_uri()+'?mode=ro',uri=True)) as db, closing(sqlite3.connect(target)) as output:
        db.backup(output,pages=128,progress=progress,sleep=.01)
    target.chmod(0o600)


def backup_fleet(registry_path, accounts_path, destination):
    destination=Path(destination).expanduser().absolute()
    if destination.exists() or destination.is_symlink(): raise ValueError('备份目标已存在，请选择新文件')
    destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.fleet-backup-',dir=destination.parent) as temporary:
        root=Path(temporary); root.chmod(0o700)
        files={'fleet.sqlite':Path(registry_path)}
        if accounts_path: files['accounts.sqlite']=Path(accounts_path)
        manifest={'format':FORMAT,'product_version':PRODUCT_VERSION,'protocol':PROTOCOL_VERSION,
                  'created':time.time(),'contains_credentials':True,'files':{},
                  'excluded':['边缘数据库与图像','语言模型、运行时与集中视觉配方','网关服务密钥、控制器与浏览器会话'],
                  'consistency':'各 SQLite 分别在线快照；不声称跨库原子快照'}
        total=0
        for name, source in files.items():
            if source.is_symlink() or source.stat().st_size>MAX_BYTES: raise ValueError('源数据库为链接或超过备份上限')
            snapshot(source,root/name)
            inspect_database(root/name,'fleet' if name=='fleet.sqlite' else 'accounts')
            length=(root/name).stat().st_size; total+=length
            if total>MAX_BYTES: raise ValueError('运维备份超过 256 MiB 上限')
            manifest['files'][name]={'bytes':length,'sha256':hashlib.sha256((root/name).read_bytes()).hexdigest()}
        package=root/'backup.zip'
        with ZipFile(package,'x',compression=ZIP_STORED) as archive:
            for name in files: archive.write(root/name,name)
            archive.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False))
        package.chmod(0o600)
        # Hard-link publication is exclusive, unlike replace(), and stays on the same filesystem.
        os.link(package,destination)
    return {'path':str(destination),'created':manifest['created'],'contains_credentials':True,
            'files':list(manifest['files']),'message':'备份包含工位密钥及账号摘要，须按凭据保护；不包含边缘证据与模型文件。'}


def restore_fleet(source, destination):
    destination=Path(destination).expanduser().absolute()
    if destination.exists() or destination.is_symlink(): raise ValueError('恢复只允许不存在的新目录，不覆盖当前运维数据')
    destination.parent.mkdir(parents=True,exist_ok=True)
    try:
        with ZipFile(source) as archive:
            infos=archive.infolist()
            names=[i.filename for i in infos]
            if (len(infos)>3 or len(set(names))!=len(names) or 'manifest.json' not in names
                    or set(names)-ALLOWED-{'manifest.json'} or 'fleet.sqlite' not in names):
                raise ValueError('运维备份文件范围无效')
            if any(i.compress_type!=ZIP_STORED or stat.S_ISLNK(i.external_attr>>16) or i.is_dir() for i in infos):
                raise ValueError('运维备份不接受压缩、链接或目录项')
            if archive.getinfo('manifest.json').file_size>16384 or sum(i.file_size for i in infos)>MAX_BYTES+16384:
                raise ValueError('运维备份超过体积上限')
            manifest=json.loads(archive.read('manifest.json'))
            if (manifest.get('format')!=FORMAT or manifest.get('protocol')!=PROTOCOL_VERSION
                    or not isinstance(manifest.get('files'),dict) or set(manifest['files'])!=set(names)-{'manifest.json'}):
                raise ValueError('运维备份版本或清单不兼容')
            with tempfile.TemporaryDirectory(prefix='.fleet-restore-',dir=destination.parent) as temporary:
                root=Path(temporary)/'restored'; root.mkdir(mode=0o700)
                for name,record in manifest['files'].items():
                    info=archive.getinfo(name)
                    if type(record.get('bytes')) is not int or record['bytes']!=info.file_size: raise ValueError('运维备份文件大小不符')
                    target=root/name
                    with archive.open(name) as reader, target.open('xb') as writer:
                        shutil.copyfileobj(reader,writer,1024**2)
                    target.chmod(0o600)
                    if hashlib.sha256(target.read_bytes()).hexdigest()!=record.get('sha256'): raise ValueError('运维备份摘要不符')
                    inspect_database(target,'fleet' if name=='fleet.sqlite' else 'accounts')
                # Restore is an inactive copy. No queued work or connected stations are enabled.
                with closing(sqlite3.connect(root/'fleet.sqlite')) as db:
                    with db:
                        db.execute('UPDATE inventory SET enabled=0,revision=revision+1')
                        for row in db.execute("SELECT record FROM fleet_jobs WHERE status IN ('queued','sending','running')").fetchall():
                            record=json.loads(row[0]); record.update(status='interrupted' if record['status']=='queued' else 'unknown',message='从备份恢复；人工核对原工位，不自动重发',finished=time.time())
                            db.execute('UPDATE fleet_jobs SET status=?,record=? WHERE id=?',(record['status'],json.dumps(record,ensure_ascii=False),record['id']))
                        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fleet_releases'").fetchone():
                            for row in db.execute('SELECT id,record FROM fleet_releases').fetchall():
                                record=json.loads(row[1]); record.update(status='paused',restart_interrupted=True,message='发布计划从备份恢复；所有工位停用，不自动推进或重发')
                                db.execute('UPDATE fleet_releases SET record=? WHERE id=?',(json.dumps(record,ensure_ascii=False),row[0]))
                if 'accounts.sqlite' in names:
                    with closing(sqlite3.connect(root/'accounts.sqlite')) as db:
                        with db: db.execute("UPDATE access_audit SET result='unknown_after_restore' WHERE result='intent'")
                write_receipt(root/'fleet.json',{'stations':[]})
                write_receipt(root/'restoration.json',{'format':FORMAT,'restored':time.time(),'source_created':manifest['created'],
                    'stations_disabled':True,'tasks_not_resent':True,'model_assets_excluded':True})
                if destination.exists() or destination.is_symlink(): raise ValueError('恢复目标已被创建')
                # mkdir reservation prevents another restore from replacing this destination.
                destination.mkdir(mode=0o700)
                try:
                    for path in root.iterdir(): path.rename(destination/path.name)
                except Exception:
                    shutil.rmtree(destination); raise
    except (BadZipFile, KeyError, TypeError, sqlite3.Error) as error:
        raise ValueError('运维备份损坏或结构不兼容') from error
    return {'directory':str(destination),'message':'已恢复到新目录，全部工位停用、任务不重发。重新准备网关密钥，检查部署后逐工位核验启用；视觉配方需重新登记。'}
