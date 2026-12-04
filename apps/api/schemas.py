from __future__ import annotations

from ninja import Schema


class OkOut(Schema):
    ok: bool = True
