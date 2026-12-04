from __future__ import annotations

from django.db import models


class Level(models.TextChoices):
    ALARM = "alarm", "Alarm"
    SUGGESTION = "suggestion", "Suggestion"
    INFO = "info", "Info"


LEVEL_RANK: dict[str, int] = {
    Level.INFO: 0,
    Level.SUGGESTION: 1,
    Level.ALARM: 2,
}


def at_least(level: str, minimum: str) -> bool:
    return LEVEL_RANK.get(level, 0) >= LEVEL_RANK.get(minimum, 0)
