from __future__ import annotations

import datetime as dt

from ninja import Schema


class ExtensionEntry(Schema):
    database: str
    name: str
    schema_name: str
    version: str
    description: str


class ExtensionsOut(Schema):
    sampled_at: dt.datetime | None
    items: list[ExtensionEntry]


class SettingRow(Schema):
    name: str
    value: str
    unit: str
    boot_val: str
    reset_val: str
    source: str
    short_desc: str
    category: str
    vartype: str
    overridden: bool


class SettingsOut(Schema):
    sampled_at: dt.datetime | None
    items: list[SettingRow]
