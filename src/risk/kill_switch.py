from __future__ import annotations

import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


class KillSwitch:
    """Emergency shutdown mechanism.

    Can be triggered manually or automatically when risk limits are breached.
    Once engaged, all trading is halted until manually reset.
    """

    def __init__(self) -> None:
        self._engaged = False
        self._reason = ""
        self._engaged_at: datetime | None = None

    @property
    def is_engaged(self) -> bool:
        return self._engaged

    @property
    def reason(self) -> str:
        return self._reason

    def engage(self, reason: str) -> None:
        """Engage the kill switch, halting all trading."""
        if self._engaged:
            return
        self._engaged = True
        self._reason = reason
        self._engaged_at = datetime.now(timezone.utc)
        logger.critical("KILL SWITCH ENGAGED: %s", reason)

    def reset(self) -> None:
        """Reset the kill switch, allowing trading to resume."""
        if not self._engaged:
            return
        logger.warning(
            "Kill switch reset. Was engaged since %s for: %s",
            self._engaged_at,
            self._reason,
        )
        self._engaged = False
        self._reason = ""
        self._engaged_at = None

    def check(self) -> bool:
        """Return True if trading is allowed (kill switch not engaged)."""
        return not self._engaged
