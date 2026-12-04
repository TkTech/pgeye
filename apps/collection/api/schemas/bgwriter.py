from __future__ import annotations

import datetime as dt

from ninja import Schema


class BgwriterPoint(Schema):
    bucket: dt.datetime
    checkpoints_timed: int | None
    checkpoints_req: int | None
    checkpoint_write_time_ms: float | None
    checkpoint_sync_time_ms: float | None
    buffers_checkpoint: int | None
    buffers_clean: int | None
    buffers_backend: int | None
    buffers_alloc: int | None


class BgwriterOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[BgwriterPoint]
