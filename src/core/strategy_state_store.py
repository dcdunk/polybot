from __future__ import annotations

import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

logger = logging.getLogger(__name__)


class StrategyStateStore:
    """Persists runtime strategy enable/disable state as JSON."""

    def __init__(self, path: str) -> None:
        self._path = Path(path)

    def load(self, defaults: dict[str, bool]) -> dict[str, bool]:
        """Load state from disk and merge with known defaults.

        Unknown strategy keys are ignored. Missing file falls back to defaults.
        """
        merged = dict(defaults)
        if not self._path.exists():
            return merged

        try:
            raw = json.loads(self._path.read_text())
        except (OSError, json.JSONDecodeError):
            logger.warning(
                "Failed to read strategy state file, using defaults: %s",
                self._path,
            )
            return merged

        if not isinstance(raw, dict):
            logger.warning(
                "Invalid strategy state payload (expected object), using defaults: %s",
                self._path,
            )
            return merged

        for key, value in raw.items():
            if key in merged and isinstance(value, bool):
                merged[key] = value
        return merged

    def save(self, state: dict[str, bool]) -> None:
        """Save state atomically to disk."""
        self._path.parent.mkdir(parents=True, exist_ok=True)

        temp_path: Path | None = None
        try:
            with NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self._path.parent),
                delete=False,
            ) as handle:
                json.dump(state, handle, indent=2, sort_keys=True)
                handle.write("\n")
                temp_path = Path(handle.name)
            temp_path.replace(self._path)
        except OSError:
            logger.exception("Failed to persist strategy state: %s", self._path)
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
