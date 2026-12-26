from __future__ import annotations

from typing import Optional


class KiwiError(Exception):
    """An answer the API refused, with its status and reason."""

    def __init__(self, status: int, message: str = "", retry_after: Optional[int] = None) -> None:
        self.status = status
        self.message = message or f"kiwikv answered {status}"
        #: Seconds to wait, on 429.
        self.retry_after = retry_after
        super().__init__(status, self.message, retry_after)

    def __str__(self) -> str:
        return f"{self.message} ({self.status})"

    @property
    def is_conflict(self) -> bool:
        """412: ``if_match`` or ``only_if_new`` didn't hold."""
        return self.status == 412

    @property
    def is_rate_limited(self) -> bool:
        return self.status == 429

    @property
    def is_read_only(self) -> bool:
        """403: a read-only key tried to write, or the key is outside this API key's prefix."""
        return self.status == 403
