"""Client address for rate limiting, honouring only explicitly trusted proxies.

Run Uvicorn with --no-proxy-headers. Otherwise it rewrites the peer from
X-Forwarded-For itself (trusting localhost by default) before this code runs.
"""

import ipaddress

from starlette.requests import Request

# One shared key for peers without a usable address; never key on raw peer text.
UNKNOWN = "unknown"


def _address(value: str):
    value = value.strip()
    if value.startswith("["):  # [2001:db8::1]:443
        value = value[1:].split("]", 1)[0]
    elif value.count(":") == 1:  # 203.0.113.9:51234
        value = value.split(":", 1)[0]
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    # Dual-stack sockets report IPv4 peers as ::ffff:a.b.c.d.
    return getattr(address, "ipv4_mapped", None) or address


def _key(address, ipv6_prefix: int) -> str:
    if address.version == 6 and ipv6_prefix < 128:
        return str(ipaddress.ip_network(f"{address}/{ipv6_prefix}", strict=False))
    return str(address)


def client_ip(
    request: Request,
    trusted_networks,
    *,
    trust_unix: bool = False,
    ipv6_prefix: int = 128,
) -> str:
    """Return the rate-limit key of the nearest address not owned by a trusted proxy.

    X-Forwarded-For is read only when the direct peer is trusted (a trusted
    network, or a Unix-socket peer with trust_unix), and from the right: each
    trusted proxy appends the address it received the request from, so entries
    left of the first untrusted hop may be forged by the client. IPv6 addresses
    are grouped by ipv6_prefix bits.
    """
    peer = request.client.host if request.client else ""
    address = None
    if peer:
        address = _address(peer)
        if address is None:
            return UNKNOWN
        if not any(address in network for network in trusted_networks):
            return _key(address, ipv6_prefix)
    elif not trust_unix:
        return UNKNOWN
    hops = [
        hop
        for header in request.headers.getlist("x-forwarded-for")
        for hop in header.split(",")
        if hop.strip()
    ]
    for hop in reversed(hops):
        candidate = _address(hop)
        if candidate is None:
            # A malformed entry from a trusted proxy: never trust anything left of it.
            break
        address = candidate
        if not any(address in network for network in trusted_networks):
            return _key(address, ipv6_prefix)
    return UNKNOWN if address is None else _key(address, ipv6_prefix)
