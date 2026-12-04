from __future__ import annotations

import datetime as dt

from ninja import Schema

from apps.api.pagination import Page


class StorageDatabaseNode(Schema):
    database: str
    size_bytes: int
    relation_count: int


class StorageDatabasesOut(Schema):
    sampled_at: dt.datetime | None
    total_bytes: int
    items: list[StorageDatabaseNode]


class StorageRelationNode(Schema):
    schema_name: str
    relation: str
    total_bytes: int
    heap_bytes: int
    toast_bytes: int
    indexes_bytes: int


class StorageRelationsPage(Page[StorageRelationNode]):
    sampled_at: dt.datetime | None
    database: str
    total_bytes: int


class StorageIndexNode(Schema):
    index_name: str
    size_bytes: int
    is_unique: bool
    is_primary: bool
    is_valid: bool


class StorageRelationDetailOut(Schema):
    sampled_at: dt.datetime | None
    database: str
    schema_name: str
    relation: str
    heap_bytes: int
    toast_bytes: int
    indexes_bytes: int
    indexes: list[StorageIndexNode]
