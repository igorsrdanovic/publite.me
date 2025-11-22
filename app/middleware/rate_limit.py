"""Rate limiting middleware for the application"""
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, Tuple

from fastapi import HTTPException, Request, status
from starlette.middleware.base import BaseHTTPMiddleware


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Simple in-memory rate limiting middleware.
    For production, consider using Redis-based rate limiting.
    """

    def __init__(self, app, requests_per_minute: int = 60):
        super().__init__(app)
        self.requests_per_minute = requests_per_minute
        self.request_counts: Dict[str, list] = defaultdict(list)
        self.last_cleanup = datetime.now(timezone.utc)

    def _get_client_identifier(self, request: Request) -> str:
        """Get client identifier from request (IP address)"""
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            return forwarded_for.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def _cleanup_old_requests(self):
        """Remove request timestamps older than 1 minute"""
        now = datetime.now(timezone.utc)
        # Only cleanup every 60 seconds
        if (now - self.last_cleanup).seconds < 60:
            return

        cutoff = now - timedelta(minutes=1)
        for client_id in list(self.request_counts.keys()):
            self.request_counts[client_id] = [
                ts for ts in self.request_counts[client_id] if ts > cutoff
            ]
            # Remove empty entries
            if not self.request_counts[client_id]:
                del self.request_counts[client_id]

        self.last_cleanup = now

    def _should_rate_limit(self, path: str) -> bool:
        """Determine if a path should be rate limited"""
        # Apply stricter limits to sensitive endpoints
        sensitive_paths = [
            "/admin/login",
            "/admin/setup",
            "/blog/",
            "/verify-comment",
        ]
        return any(path.startswith(p) for p in sensitive_paths)

    def _get_rate_limit(self, path: str) -> int:
        """Get rate limit for specific path"""
        # Stricter limits for login/auth endpoints
        if path.startswith("/admin/login") or path.startswith("/admin/setup"):
            return 10  # 10 requests per minute
        # Medium limits for comment endpoints
        if "/comment" in path:
            return 20  # 20 requests per minute
        # Default limit
        return self.requests_per_minute

    async def dispatch(self, request: Request, call_next):
        """Process the request and apply rate limiting"""
        # Skip rate limiting for static files and media
        if request.url.path.startswith(("/static/", "/media/", "/health")):
            return await call_next(request)

        # Skip if path doesn't need rate limiting
        if not self._should_rate_limit(request.url.path):
            return await call_next(request)

        # Cleanup old entries periodically
        self._cleanup_old_requests()

        client_id = self._get_client_identifier(request)
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(minutes=1)

        # Get requests from this client in the last minute
        recent_requests = [
            ts for ts in self.request_counts[client_id] if ts > cutoff
        ]

        # Get appropriate rate limit for this path
        rate_limit = self._get_rate_limit(request.url.path)

        # Check if rate limit exceeded
        if len(recent_requests) >= rate_limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded. Maximum {rate_limit} requests per minute.",
                headers={"Retry-After": "60"},
            )

        # Record this request
        self.request_counts[client_id].append(now)

        # Process the request
        response = await call_next(request)
        return response
