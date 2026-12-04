from __future__ import annotations

import base64
import datetime as dt
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TypeGuard, overload

from django.db import connection
from django.utils import timezone
from ninja import Schema
from ninja.errors import HttpError
from pydantic import BaseModel, Field, field_validator

from apps.api.sql import SqlParameter

PAGE_SIZE_DEFAULT = 200
PAGE_SIZE_MAX = 1000


class Page[T](Schema):
    items: list[T]
    next_cursor: str | None


class PageParams(Schema):
    sort: str | None = Field(default=None, description="<col>:<asc|desc>")
    cursor: str | None = None
    q: str | None = None
    limit: int = Field(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX)

    @field_validator("q")
    @classmethod
    def validate_search_text(cls, value: str | None) -> str | None:
        """Reject NUL characters before passing search text to PostgreSQL."""
        if value is not None and "\x00" in value:
            raise ValueError("Search text contains a null character.")
        return value


@dataclass(frozen=True)
class SortKey:
    name: str
    expr: str
    text: bool = False


def encode_cursor(sort_value: object, pk: str, pin: str | None = None) -> str:
    """Encode the sort value, row ID and optional snapshot boundary in a URL-safe token."""
    payload = [sort_value, pk] if pin is None else [sort_value, pk, pin]
    return base64.urlsafe_b64encode(json.dumps(payload, default=str).encode()).decode()


def _cursor_text(value: object) -> TypeGuard[str]:
    """Check that the cursor field contains text PostgreSQL can accept."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _cursor_payload(raw: str) -> tuple[object, str] | tuple[object, str, object]:
    """Decode the cursor and validate its shape before using any field."""
    try:
        decoded = json.loads(base64.b64decode(raw, altchars=b"-_", validate=True))
    except (ValueError, RecursionError) as exc:
        raise HttpError(400, "Invalid cursor.") from exc
    if not (isinstance(decoded, list) and len(decoded) in (2, 3) and _cursor_text(decoded[1])):
        raise HttpError(400, "Invalid cursor.")
    return (decoded[0], decoded[1]) if len(decoded) == 2 else (decoded[0], decoded[1], decoded[2])


@overload
def decode_cursor(raw: str | None, sort_key: SortKey) -> tuple[Decimal | str, str] | None: ...


@overload
def decode_cursor(raw: str | None, sort_key: None = None) -> tuple[object, str] | None: ...


def decode_cursor(raw: str | None, sort_key: SortKey | None = None) -> tuple[object, str] | None:
    """Validate the sort value against the selected key and return it with the row ID."""
    if not raw:
        return None
    value, pk, *_ = _cursor_payload(raw)
    if sort_key is not None:
        if sort_key.text:
            if not _cursor_text(value):
                raise HttpError(400, "Invalid text sort value.")
        else:
            try:
                if type(value) not in (int, float, str):
                    raise ValueError
                value = Decimal(str(value))
                if (
                    not value.is_finite()
                    or (value and abs(value.adjusted()) > 308)
                    or value.copy_abs() > Decimal("1.7976931348623157e308")
                ):
                    raise ValueError
            except (ValueError, InvalidOperation) as exc:
                raise HttpError(400, "Invalid numeric sort value.") from exc
    return value, pk


def page_until(raw: str | None, until: dt.datetime | None) -> dt.datetime | None:
    """Keep every page on the original as-of time. Legacy cursors have no pin."""
    if not raw:
        return until
    payload = _cursor_payload(raw)
    if len(payload) == 2:
        return until
    try:
        if not isinstance(payload[2], str):
            raise ValueError
        pin = dt.datetime.fromisoformat(payload[2])
        if timezone.is_naive(pin) or pin > timezone.now():
            raise ValueError
        return pin.astimezone(dt.UTC)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HttpError(400, "Invalid cursor timestamp.") from exc


def search_pattern(q: str) -> str:
    return f"%{connection.ops.prep_for_like_query(q)}%"


def parse_sort(
    value: str | None, allowed: dict[str, SortKey], default: str
) -> tuple[SortKey, bool]:
    """Resolve the requested sort column and direction against the allowed keys."""
    raw = value or default
    name, _, direction = raw.partition(":")
    direction = direction or "desc"
    if direction not in {"asc", "desc"}:
        raise HttpError(400, f"Invalid sort direction: {direction}")
    if name not in allowed:
        raise HttpError(400, f"Unknown sort field: {name}")
    return allowed[name], direction == "desc"


def keyset_clauses(
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
    *,
    extra_params: dict[str, SqlParameter] | None = None,
) -> tuple[str, str, dict[str, SqlParameter]]:
    """Build the cursor boundary and ordering for a keyset query.

    :returns: The boundary clause, ordering clause and bound parameters. The query fetches
        one extra row to detect another page.
    """
    params: dict[str, SqlParameter] = dict(extra_params or {})
    params["limit"] = limit + 1
    boundary = ""
    if cursor is not None:
        cur_sort, cur_pk = cursor
        op = "<" if descending else ">"
        boundary = (
            f"AND ({sort_expr} {op} %(cur_sort)s "
            f"OR ({sort_expr} = %(cur_sort)s AND _pk > %(cur_pk)s))"
        )
        params["cur_sort"] = cur_sort
        params["cur_pk"] = cur_pk
    order_by = f"{sort_expr} {'DESC' if descending else 'ASC'}"
    return boundary, order_by, params


@dataclass(frozen=True)
class KeysetRow[T]:
    item: T
    sort_value: object
    pk: str


def execute_keyset[T: BaseModel](
    sql_template: str,
    *,
    filters: list[str],
    boundary: str,
    order_by: str,
    params: dict[str, SqlParameter],
    model: type[T],
    sort_expr: str,
    comparison_model: type[BaseModel] | None = None,
) -> list[KeysetRow[T]]:
    """Read a keyset page, including comparison values when the query selects them."""
    sql = sql_template.format(
        filters="\n".join(filters),
        boundary=boundary,
        order_by=order_by,
    )
    with connection.cursor() as cur:
        cur.execute(sql, params)
        if cur.description is None:
            raise ValueError("Expected a result set from the keyset query")
        columns = [column[0] for column in cur.description]
        comparison = [col for col in columns if col.startswith("was_")]
        result: list[KeysetRow[T]] = []
        for values in cur.fetchall():
            record = dict(zip(columns, values, strict=True))
            if comparison and comparison_model is not None:
                record["was"] = comparison_model.model_construct(
                    **{col.removeprefix("was_"): record[col] for col in comparison}
                )
            pk: str = record["_pk"]
            result.append(KeysetRow(model.model_construct(**record), record[sort_expr], pk))
        return result
