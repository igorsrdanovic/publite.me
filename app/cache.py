"""Simple in-memory caching for frequently accessed data"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional


class SimpleCache:
    """
    Simple in-memory cache with TTL support.
    For production with multiple workers, consider using Redis.
    """

    def __init__(self, default_ttl_seconds: int = 300):
        """
        Initialize the cache.

        Args:
            default_ttl_seconds: Default time-to-live for cached items in seconds
        """
        self._cache: Dict[str, tuple[Any, datetime]] = {}
        self.default_ttl = timedelta(seconds=default_ttl_seconds)

    def get(self, key: str) -> Optional[Any]:
        """
        Get a value from the cache.

        Args:
            key: The cache key

        Returns:
            The cached value if it exists and hasn't expired, None otherwise
        """
        if key not in self._cache:
            return None

        value, expiry = self._cache[key]

        # Check if expired
        if datetime.now(timezone.utc) > expiry:
            del self._cache[key]
            return None

        return value

    def set(
        self, key: str, value: Any, ttl_seconds: Optional[int] = None
    ) -> None:
        """
        Set a value in the cache.

        Args:
            key: The cache key
            value: The value to cache
            ttl_seconds: Time-to-live in seconds (uses default if not specified)
        """
        if ttl_seconds is not None:
            ttl = timedelta(seconds=ttl_seconds)
        else:
            ttl = self.default_ttl

        expiry = datetime.now(timezone.utc) + ttl
        self._cache[key] = (value, expiry)

    def delete(self, key: str) -> None:
        """
        Delete a value from the cache.

        Args:
            key: The cache key to delete
        """
        if key in self._cache:
            del self._cache[key]

    def clear(self) -> None:
        """Clear all cached values"""
        self._cache.clear()

    def cleanup_expired(self) -> None:
        """Remove all expired entries from the cache"""
        now = datetime.now(timezone.utc)
        expired_keys = [
            key for key, (_, expiry) in self._cache.items() if now > expiry
        ]
        for key in expired_keys:
            del self._cache[key]


# Global cache instances
markdown_cache = SimpleCache(default_ttl_seconds=600)  # 10 minutes
settings_cache = SimpleCache(default_ttl_seconds=300)  # 5 minutes
