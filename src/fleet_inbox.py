"""Read-only pending evidence aggregation, with explicit per-station coverage."""
import asyncio
import time
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Query
from src.protocol import PROTOCOL_VERSION


def install_inbox(app, registry):
    @app.get('/api/fleet/inbox')
    async def inbox(station_id: str | None = Query(default=None, max_length=48),
                    before: int | None = Query(default=None, ge=1), limit: int = Query(default=20, ge=1, le=50)):
        if before and not station_id: raise HTTPException(422, '分页必须指定工位')
        edges = registry.stations()
        if station_id:
            edges = [e for e in edges if e['id']==station_id]
            if not edges: raise HTTPException(404, '工位不存在')
        async def read(edge):
            result={'id':edge['id'], 'name':edge['name'], 'status':'disabled' if not edge['enabled'] else 'unavailable',
                    'items':[], 'next_before':None, 'pending_count':None, 'observed_at':None}
            if not edge['enabled']: return result
            query = urlencode({'limit':limit, **({'before':before} if before else {})})
            try:
                response=await app.state.client.get(edge['endpoint']+'/api/inbox?'+query,
                    headers={'Authorization':'Bearer '+edge['key'], 'X-Spark-Station-Id':edge['id']}, timeout=4)
                response.raise_for_status()
                if response.headers.get('x-spark-station-id')!=edge['id'] or response.headers.get('x-spark-protocol')!=PROTOCOL_VERSION:
                    raise ValueError('identity')
                body=response.json()
                if (body.get('scope')!='active_database' or not isinstance(body.get('items'),list)
                        or type(body.get('pending_count')) is not int or body['pending_count']<0
                        or len(body['items'])>limit): raise ValueError('invalid inbox')
                items=[]
                for item in body['items']:
                    if (type(item.get('id')) is not int or item['id']<1 or not isinstance(item.get('session'),str)
                            or not item['session'].isalnum() or len(item['session'])>100): raise ValueError('event identity')
                    items.append({k:item.get(k) for k in ('id','session','created','trigger','drift_type','source')})
                cursor=body.get('next_before')
                if cursor is not None and (type(cursor) is not int or not items or cursor!=items[-1]['id']): raise ValueError('cursor')
                if before and any(item['id']>=before for item in items): raise ValueError('page')
                result.update(status='available',items=items,next_before=cursor,pending_count=body['pending_count'],observed_at=time.time())
            except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
                result['error']='待办暂不可读取或身份不匹配；不能据此判断没有待办'
            return result
        return {'stations':await asyncio.gather(*(read(edge) for edge in edges)), 'queried_at':time.time(),
                'scope':'active_databases_only'}
