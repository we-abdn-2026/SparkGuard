"""Administrator gateway recovery operations, never touching edge evidence."""
import asyncio
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.fleet_backup import backup_fleet, restore_fleet


class BackupRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    destination: str = Field(min_length=1,max_length=2000)
    acknowledge_credentials: bool = False


class RestoreRequest(BackupRequest):
    source: str = Field(min_length=1,max_length=2000)


def install_operations(app, registry, access):
    lock=asyncio.Lock()
    @app.get('/api/fleet/operations')
    def operations():
        return {'accounts_configured':bool(access.identity), 'busy':lock.locked(),
                'scope':['工位登记及设备访问密钥','集中模型维护历史','个人账号与操作审计（如已配置）'],
                'excluded':['边缘证据与采集文件','视觉配方与语言模型','网关服务密钥与进程控制凭据'],
                'restore':'仅创建新目录，恢复后的工位全部停用，维护不重发；当前入口不切换配置。'}
    async def run(command, operation):
        if not command.acknowledge_credentials: raise HTTPException(422,'请确认备份含凭据并使用受保护目录')
        if lock.locked(): raise HTTPException(409,'运维备份／恢复进行中')
        async with lock:
            try: return await asyncio.to_thread(operation)
            except (OSError, ValueError, RuntimeError) as error:
                # File/database errors may contain credentials. Public responses stay bounded.
                raise HTTPException(422,'运维文件无法核验或目标已存在；检查部署目录、文件范围和权限，原数据未覆盖') from error
    @app.post('/api/fleet/operations/backup')
    async def backup(command: BackupRequest):
        return await run(command,lambda:backup_fleet(registry.path,access.identity.path if access.identity else None,Path(command.destination)))
    @app.post('/api/fleet/operations/restore')
    async def restore(command: RestoreRequest):
        return await run(command,lambda:restore_fleet(Path(command.source),Path(command.destination)))
