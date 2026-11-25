"""Signed delivery to an HTTPS endpoint, with public DNS destinations pinned for the request."""
import asyncio
import hashlib
import hmac
import ipaddress
import socket
from time import time

import httpx


def endpoint(value: str) -> httpx.URL:
    try:
        url = httpx.URL(value)
    except (ValueError, httpx.InvalidURL) as exc:
        raise ValueError("Enter a valid HTTPS webhook URL") from exc
    if url.scheme != "https" or not url.host or url.userinfo or url.fragment or url.port not in (None, 443):
        raise ValueError("The webhook must be a public HTTPS URL on port 443, without a fragment or user information")
    try:
        address = ipaddress.ip_address(url.host)
    except ValueError:
        if "." not in url.host or url.host.endswith((".local", ".localhost", ".internal", ".lan", ".")):
            raise ValueError("The webhook must use a public hostname")
    else:
        if not public_address(address):
            raise ValueError("The webhook must use a public IP address")
    return url


def public_address(address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return public_address(address.ipv4_mapped)
    if isinstance(address, ipaddress.IPv6Address) and (
        address not in ipaddress.IPv6Network("2000::/3") or address.sixtofour is not None or address.teredo is not None
    ):
        return False
    return address.is_global and not (address.is_multicast or address.is_reserved)


async def public_ips(url: httpx.URL) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        entries = await asyncio.wait_for(loop.getaddrinfo(url.raw_host.decode("ascii"), 443, type=socket.SOCK_STREAM), 3)
    except (OSError, TimeoutError) as exc:
        raise RuntimeError("Webhook DNS lookup failed") from exc
    addresses = list(dict.fromkeys(entry[4][0] for entry in entries))
    if not addresses or any(not public_address(ipaddress.ip_address(ip)) for ip in addresses):
        raise ValueError("Webhook DNS did not resolve only to public addresses")
    return addresses


async def deliver(client: httpx.AsyncClient, url: httpx.URL, payload: bytes, secret: str, event_id: str) -> int:
    addresses = await public_ips(url)
    timestamp = str(int(time()))
    signature = hmac.new(secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    hostname = url.raw_host.decode("ascii")
    headers = {
        "Host": f"[{hostname}]" if ":" in hostname else hostname,
        "Content-Type": "application/json",
        "X-Trade-Timestamp": timestamp,
        "X-Trade-Signature": f"sha256={signature}",
        "X-Trade-Event-ID": event_id,
    }
    # Pin DNS to the checked address. TLS still verifies the original hostname.
    async with asyncio.timeout(8):
        for address in addresses[:3]:
            try:
                async with client.stream(
                    "POST", url.copy_with(host=address), headers=headers, content=payload,
                    extensions={"sni_hostname": hostname},
                ) as response:
                    return response.status_code
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
    raise RuntimeError("Webhook connection failed")
