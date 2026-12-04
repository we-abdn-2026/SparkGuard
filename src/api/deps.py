"""Request-scoped access to application-owned dependencies.

Routers never capture a workstation or remote configuration at import time.
The factory owns configuration; lifespan owns workstation and path access.
"""

from fastapi import Request

from src.api.service import Workstation
from src.path_access import PathAccess
from src.remote_access import RemoteAccess


def station(request: Request) -> Workstation:
    return (request.app.state.lab if request.url.path.startswith('/api/lab/')
            else request.app.state.station)


def path_access(request: Request) -> PathAccess:
    return request.app.state.path_access


def remote_config(request: Request) -> RemoteAccess | None:
    return request.app.state.remote


def station_id(request: Request) -> str:
    remote = remote_config(request)
    return remote.station_id if remote else 'local'


def control_actor(request: Request) -> str:
    remote = remote_config(request)
    actor = remote.actor(request) if remote else {'username':'local-operator'}
    # Only authenticated machine credentials may carry the gateway's verified actor.
    forwarded = request.headers.get('x-spark-actor', '')
    if actor and actor['username']=='service' and forwarded and len(forwarded)<=100 and forwarded.isascii():
        return 'gateway:'+forwarded
    return actor['username'] if actor else 'unknown'
