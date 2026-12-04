from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import cast
from uuid import UUID

from django.db import connection
from psycopg import Cursor
from psycopg.rows import RowFactory, dict_row, kwargs_row
from psycopg.types.json import JsonbLoader
from pydantic import BaseModel

type SqlParameter = (
    None
    | bool
    | int
    | float
    | str
    | bytes
    | Decimal
    | dt.date
    | UUID
    | list[int]
    | list[str]
    | list[UUID]
)


type SqlParameters = Mapping[str, SqlParameter] | Sequence[SqlParameter]


def _query[Row](sql: str, params: SqlParameters, factory: RowFactory[Row]) -> list[Row]:
    """Read PostgreSQL values using the requested row factory."""
    with connection.cursor() as cursor:
        pg_cursor: Cursor[Row] = cursor.cursor
        pg_cursor.row_factory = factory
        # Django leaves jsonb as text for JSONField. Raw queries bypass that field.
        pg_cursor.adapters.register_loader("jsonb", JsonbLoader)
        cursor.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def fetch_rows[Row: Mapping[str, object]](
    sql: str, params: SqlParameters, row: type[Row]
) -> list[Row]:
    """Read dictionaries with the column names and types declared by the query owner."""
    return cast(list[Row], _query(sql, params, dict_row))


def fetch_models[Model: BaseModel](
    sql: str, params: SqlParameters, model: type[Model]
) -> list[Model]:
    """Populate flat response models directly from their SQL projections."""
    return _query(sql, params, kwargs_row(model.model_construct))
