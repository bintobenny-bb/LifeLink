import ipaddress
from django.conf import settings
from django.core.cache import cache


def _parse_ip(raw_value):
    """Return normalized IP string if valid IPv4/IPv6 address, else None."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return None
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return None


def _is_trusted_proxy(ip_str):
    """Return True only when ``ip_str`` matches an explicitly configured trusted proxy."""
    parsed_ip = _parse_ip(ip_str)
    if parsed_ip is None:
        return False
    ip_obj = ipaddress.ip_address(parsed_ip)
    trusted_entries = getattr(settings, "TRUSTED_PROXY_IPS", ()) or ()
    for entry in trusted_entries:
        candidate = (entry or "").strip()
        if not candidate:
            continue
        try:
            if "/" in candidate:
                if ip_obj in ipaddress.ip_network(candidate, strict=False):
                    return True
            elif ip_obj == ipaddress.ip_address(candidate):
                return True
        except ValueError:
            continue
    return False


def get_client_ip(request):
    """Extract originating client IP without trusting unverified X-Forwarded-For headers."""
    if request is None:
        return None

    remote_ip = _parse_ip(request.META.get("REMOTE_ADDR", ""))
    if remote_ip is None:
        return None

    if not _is_trusted_proxy(remote_ip):
        return remote_ip

    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if not forwarded:
        return remote_ip

    parsed_chain = []
    for part in forwarded.split(","):
        parsed = _parse_ip(part)
        if parsed is not None:
            parsed_chain.append(parsed)

    if not parsed_chain:
        return remote_ip

    # Walk right-to-left: the rightmost non-trusted IP was appended by the trusted proxy.
    for candidate in reversed(parsed_chain):
        if not _is_trusted_proxy(candidate):
            return candidate

    return parsed_chain[0]


def _cache_key(scope, identifier):
    return f"lifelink:rl:{scope}:{identifier}"


def check_rate_limit_with_retry(
    *, scope, identifier, limit, window_seconds, increment=True
):
    """Fixed-window shared-cache rate limiter returning (allowed, remaining, retry_after)."""
    key = _cache_key(scope, identifier)
    current = cache.get(key)
    if current is None:
        if increment:
            cache.add(key, 1, timeout=window_seconds)
            current = 1
        else:
            current = 0
        return True, max(0, limit - current), 0

    if current >= limit:
        return False, 0, window_seconds

    if increment:
        try:
            current = cache.incr(key)
        except ValueError:
            cache.set(key, current + 1, timeout=window_seconds)
            current += 1
        if current > limit:
            return False, 0, window_seconds

    return True, max(0, limit - current), 0


def check_rate_limit(*, scope, identifier, limit, window_seconds, increment=True):
    """Fixed-window rate limiter backed by Django cache returning (allowed, remaining)."""
    allowed, remaining, _ = check_rate_limit_with_retry(
        scope=scope,
        identifier=identifier,
        limit=limit,
        window_seconds=window_seconds,
        increment=increment,
    )
    return allowed, remaining


def reset_rate_limit(*, scope, identifier):
    """Clear rate-limit counter after successful verification."""
    cache.delete(_cache_key(scope, identifier))
