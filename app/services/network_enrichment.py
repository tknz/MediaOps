from functools import lru_cache
from ipaddress import ip_address
import socket
import time

import httpx

from ..config import settings


_ISP_CACHE_TTL_SECONDS = 3600
_isp_cache: dict[str, tuple[float, dict]] = {}


def _public_address(ip: str) -> str | None:
    """Only send canonical, globally routable unicast addresses to lookup services."""
    try:
        address = ip_address(ip)
    except ValueError:
        return None
    if getattr(address, 'scope_id', None) is not None:
        return None
    address = getattr(address, 'ipv4_mapped', None) or address
    if not address.is_global or address.is_multicast or address.is_reserved:
        return None
    return str(address)


def reverse_dns(ip: str) -> str | None:
    if not settings.enable_isp_lookup:
        return None
    address = _public_address(ip)
    return _resolve(address) if address else None


@lru_cache(maxsize=2048)
def _resolve(address: str) -> str | None:
    try:
        return socket.gethostbyaddr(address)[0]
    except OSError:
        return None


async def lookup_isp(ip: str) -> dict:
    unknown = {'isp': None, 'org': None, 'as': None}
    address = _public_address(ip)
    if not address:
        return {**unknown, 'isp': 'Private network'}
    if not settings.enable_isp_lookup:
        return unknown
    cached = _isp_cache.get(address)
    now = time.monotonic()
    if cached and now - cached[0] < _ISP_CACHE_TTL_SECONDS:
        return cached[1]
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f'https://ipwho.is/{address}', params={'fields': 'success,connection'})
            resp.raise_for_status()
            data = resp.json()
            conn = data.get('connection') or {}
            result = {'isp': conn.get('isp'), 'org': conn.get('org'), 'as': conn.get('asn')}
    except (httpx.HTTPError, ValueError, AttributeError):
        result = unknown
    _isp_cache[address] = (now, result)
    return result
