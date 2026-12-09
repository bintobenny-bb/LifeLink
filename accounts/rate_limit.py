from django.core.cache import cache


def get_client_ip(request):
    """Extract client IP address safely."""
    if request is None:
        return None
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    return request.META.get("REMOTE_ADDR") or None


def _cache_key(scope, identifier):
    return f"lifelink:rl:{scope}:{identifier}"


def check_rate_limit(*, scope, identifier, limit, window_seconds, increment=True):
    """Fixed-window rate limiter backed by Django cache.

    Returns ``(allowed: bool, remaining: int)``.
    """
    key = _cache_key(scope, identifier)
    current = cache.get(key)
    if current is None:
        if increment:
            cache.add(key, 1, timeout=window_seconds)
            current = 1
        else:
            current = 0
        return True, max(0, limit - current)

    if current >= limit:
        return False, 0

    if increment:
        try:
            current = cache.incr(key)
        except ValueError:
            cache.set(key, current + 1, timeout=window_seconds)
            current += 1
        if current > limit:
            return False, 0

    return True, max(0, limit - current)


def reset_rate_limit(*, scope, identifier):
    """Clear rate-limit counter after successful verification."""
    cache.delete(_cache_key(scope, identifier))
