"""Loopback-only binding, per-boot bearer token, origin/host guards, and non-blocking safety banners."""
from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlparse

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
TRUSTED_FETCH_SITES = frozenset({"same-origin", "same-site", "none"})
DAILY_LOSS_LOCK_PTS = -60.0
MAX_TRADES_PER_DAY = 4


def validate_loopback_host(host: str) -> str:
    """Strictly allow loopback bind addresses only; reject 0.0.0.0 or LAN/public hosts."""
    if not isinstance(host, str):
        raise ValueError("Host must be a loopback address string.")
    cleaned = host.strip().lower()
    if cleaned not in LOOPBACK_HOSTS:
        raise ValueError(f"Refusing non-loopback bind host {host!r}; only 127.0.0.1/localhost/::1 allowed.")
    return cleaned


def generate_boot_token() -> str:
    """Generate a per-boot cryptographically random bearer token (>= 32 hex chars)."""
    return secrets.token_hex(24)


def _extract_hostname(host_header: str) -> str:
    raw = host_header.strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        if end != -1:
            return raw[1:end]
        return raw
    if ":" in raw:
        return raw.rsplit(":", 1)[0]
    return raw


def is_trusted_host(host_header: str | None) -> bool:
    """Verify HTTP Host header points to loopback only."""
    if not host_header:
        return True
    return _extract_hostname(host_header) in LOOPBACK_HOSTS


def is_trusted_origin(
    origin_header: str | None,
    *,
    expected_port: int | None = None,
) -> bool:
    """Verify Origin header (if sent) matches this loopback desk's scheme, host, and port."""
    if not origin_header:
        return True
    parsed = urlparse(origin_header.strip())
    if parsed.scheme != "http":
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in LOOPBACK_HOSTS:
        return False
    if expected_port is not None:
        origin_port = parsed.port if parsed.port is not None else 80
        if origin_port != expected_port:
            return False
    return True


def is_trusted_fetch_site(sec_fetch_site: str | None) -> bool:
    """Block cross-site browser requests via Sec-Fetch-Site."""
    if not sec_fetch_site:
        return True
    return sec_fetch_site.strip().lower() in TRUSTED_FETCH_SITES


def check_bearer_token(
    auth_header: str | None,
    query_token: str | None,
    expected_token: str,
) -> bool:
    """Validate Authorization: Bearer <token> or ?token=<token> in constant time."""
    if not expected_token:
        return False
    candidate = ""
    if auth_header:
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            candidate = parts[1].strip()
    if not candidate and query_token:
        candidate = query_token.strip()
    if not candidate:
        return False
    return secrets.compare_digest(candidate, expected_token)


def evaluate_safety_banners(
    *,
    daily_pnl_pts: float = 0.0,
    feed_fresh: bool = True,
    trades_today: int = 0,
) -> list[dict[str, Any]]:
    """Return non-blocking read-only warning banners (never suppresses AI reasoning)."""
    banners: list[dict[str, Any]] = []
    if daily_pnl_pts <= DAILY_LOSS_LOCK_PTS:
        banners.append(
            {
                "code": "daily_loss_lock",
                "severity": "hard_warning",
                "title": "Daily Loss Lock (-60 pts)",
                "message": (
                    f"Day P&L is {daily_pnl_pts:+.1f} pts (threshold {DAILY_LOSS_LOCK_PTS:.1f} pts). "
                    "Hard read-only warning active; AI reasoning continues unfiltered."
                ),
                "non_blocking": True,
            }
        )
    if trades_today >= MAX_TRADES_PER_DAY:
        banners.append(
            {
                "code": "max_trades_lock",
                "severity": "hard_warning",
                "title": f"Max Trades/Day Lock ({trades_today}/{MAX_TRADES_PER_DAY})",
                "message": (
                    f"{trades_today} trades logged today (limit {MAX_TRADES_PER_DAY}/day). "
                    "Hard read-only warning active; AI reasoning continues unfiltered."
                ),
                "non_blocking": True,
            }
        )
    if not feed_fresh:
        banners.append(
            {
                "code": "stale_feed",
                "severity": "hard_warning",
                "title": "Stale Market Feed",
                "message": (
                    "Latest 3-minute market snapshot is stale or delayed. "
                    "Hard read-only warning active; verify live Groww quotes before acting."
                ),
                "non_blocking": True,
            }
        )
    return banners
