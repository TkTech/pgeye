from __future__ import annotations

import hmac
import logging
import time
from uuid import UUID

import zstandard as zstd
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.db.models import F
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django_ratelimit.core import get_usage
from redis.exceptions import RedisError

from apps.targets.models import TOKEN_PREFIX, Target, hash_token

from .models import IngestBatch, display_label
from .proto import pgeye_pb2

log = logging.getLogger("pgeye.ingest")

MAX_PAYLOAD_BYTES = 4 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 32 * 1024 * 1024
MAX_ENVELOPE_ROWS = 20_000
_next_redis_alert = 0.0


def _err(detail: str, *, status: int = 400) -> JsonResponse:
    return JsonResponse({"detail": detail}, status=status)


def _retry_after(request: HttpRequest, target_id: UUID) -> int:
    """Return the remaining quota delay in seconds, or zero when the request may proceed."""
    try:
        usage = get_usage(
            request,
            group="ingest.target",
            key=lambda group, request: str(target_id),
            rate=f"{settings.PGEYE_INGEST_REQUESTS_PER_MINUTE}/m",
            increment=True,
        )
    except RedisError:
        usage = None
    if usage is None:
        global _next_redis_alert
        now = time.monotonic()
        if now >= _next_redis_alert:
            _next_redis_alert = now + 60
            log.error("Redis ingest limiter unavailable; accepting uploads without a quota")
        return 0
    return max(1, usage["time_left"] + 1) if usage["should_limit"] else 0


async def _resolve_target(authorization: str | None) -> Target | None:
    """Look up candidates by token hash prefix, then authenticate against the full digest with
    a constant-time comparison.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    if not token.startswith(TOKEN_PREFIX):
        return None
    computed = hash_token(token)
    prefix = computed[:16]
    async for candidate in (
        Target.objects.select_related("organization__plan__expires_to")
        .filter(ingest_token_hash__startswith=prefix)
        .aiterator()
    ):
        if hmac.compare_digest(candidate.ingest_token_hash, computed):
            return candidate
    return None


@csrf_exempt
@require_http_methods(["POST"])
async def snapshots(request: HttpRequest) -> HttpResponse:
    """Acknowledge the sequence after the authenticated envelope passes validation and staging."""
    received_at = timezone.now()
    target = await _resolve_target(request.headers.get("Authorization"))
    if target is None:
        return _err("Invalid ingest token", status=401)
    if target.status == Target.Status.DISABLED:
        return _err("Target is disabled", status=403)

    if not target.organization.limits.ingest_enabled:
        return _err("Hosted monitoring has ended. Subscribe to resume ingest.", status=403)

    content_type = (request.headers.get("Content-Type") or "").split(";", 1)[0].strip()
    if content_type != "application/x-protobuf":
        return _err("Expected Content-Type: application/x-protobuf", status=415)

    if settings.PGEYE_INGEST_RATELIMIT_ENABLED:
        retry_after = await sync_to_async(_retry_after, thread_sensitive=False)(request, target.pk)
        if retry_after:
            response = _err("Target ingest rate limit exceeded", status=429)
            response["Retry-After"] = str(retry_after)
            return response

    body = request.body or b""
    if not body:
        return _err("Empty body")
    if len(body) > MAX_PAYLOAD_BYTES:
        return _err("Payload too large", status=413)
    wire_size = len(body)

    encoding = (request.headers.get("Content-Encoding") or "").strip().lower()
    if encoding == "zstd":
        try:
            if zstd.frame_content_size(body) > MAX_DECOMPRESSED_BYTES:
                return _err("Decoded payload too large", status=413)
            body = zstd.ZstdDecompressor(max_window_size=MAX_DECOMPRESSED_BYTES).decompress(
                body, max_output_size=MAX_DECOMPRESSED_BYTES
            )
        except zstd.ZstdError as exc:
            return _err(f"Could not decompress zstd body: {exc}")
    elif encoding and encoding != "identity":
        return _err(f"Unsupported Content-Encoding: {encoding}", status=415)

    envelope = pgeye_pb2.IngestEnvelope()
    try:
        envelope.ParseFromString(body)
    except Exception as exc:
        return _err(f"Could not decode protobuf: {exc}")
    if envelope.protocol_version != 9:
        return _err(
            f"Unsupported protocol_version {envelope.protocol_version} (server expects 9)",
            status=400,
        )

    if (
        sum(len(value) for field, value in envelope.ListFields() if field.is_repeated)
        > MAX_ENVELOPE_ROWS
    ):
        return _err("Too many records in ingest envelope", status=413)

    sequence = envelope.sequence
    if sequence > (1 << 63) - 1:
        return _err("sequence exceeds the maximum signed bigint")
    try:
        agent_id = str(UUID(envelope.agent_id)) if envelope.agent_id else None
    except ValueError:
        return _err("agent_id must be a UUID")

    # A fresh transmission clock separates skew from time spent waiting to retry
    # a sealed scan. Old agents retain the existing historical-upload window.
    offset = 0
    agent_clock = request.headers.get("X-Pgeye-Clock-Micros")
    if agent_clock is not None:
        try:
            stamp = int(agent_clock)
        except ValueError:
            return _err("Invalid agent transmission clock")
        if not 0 < stamp < 2**63:
            return _err("Invalid agent transmission clock")
        offset = int(received_at.timestamp()) * 1_000_000 + received_at.microsecond - stamp

    parts = envelope.scan_part_count
    index = envelope.scan_part_index
    first = sequence - index
    if parts > (1 << 31) - 1 or index >= parts or first < 0 or first + parts - 1 > (1 << 63) - 1:
        return _err("Invalid scan part range")
    if parts > 1 and agent_id is None:
        return _err("A split scan requires an agent_id")
    scan_start = first if parts > 1 else None

    @transaction.atomic
    def stage() -> HttpResponse | None:
        """Stage the upload only if the token and plan still permit it under the target lock."""
        with connection.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '2s'")
        live = (
            Target.objects.select_related("organization__plan__expires_to")
            .select_for_update(of=("self",), no_key=True)
            .filter(pk=target.pk)
            .first()
        )
        if live is None or not hmac.compare_digest(
            live.ingest_token_hash, target.ingest_token_hash
        ):
            return _err("Invalid ingest token", status=401)
        if live.status == Target.Status.DISABLED:
            return _err("Target is disabled", status=403)
        if not live.organization.limits.ingest_enabled:
            return _err("Hosted monitoring has ended. Subscribe to resume ingest.", status=403)
        batches = IngestBatch.objects.filter(target=live, agent_id=agent_id)
        existing = batches.filter(sequence=sequence).values("scan_start", "scan_parts").first()
        if existing:
            if existing != {"scan_start": scan_start, "scan_parts": parts}:
                return _err("Sequence belongs to a different scan", status=409)
            return JsonResponse(_ack(sequence))
        group = batches.filter(sequence__range=(first, first + parts - 1))
        reserved = batches.filter(
            status=IngestBatch.Status.WAITING,
            scan_start__lte=first + parts - 1,
        ).annotate(last_part=F("scan_start") + (F("scan_parts") - 1))
        if reserved.filter(last_part__gte=first).exclude(
            scan_start=scan_start, scan_parts=parts
        ).exists() or (parts > 1 and group.exclude(scan_start=first, scan_parts=parts).exists()):
            return _err("Inconsistent scan framing", status=409)
        batches.create(
            target=live,
            agent_id=agent_id,
            sequence=sequence,
            scan_start=scan_start,
            scan_parts=parts,
            status=IngestBatch.Status.WAITING if parts > 1 else IngestBatch.Status.PENDING,
            payload=body,
            payload_size=len(body),
            wire_size=wire_size,
            received_at=received_at,
            clock_offset_micros=offset,
        )
        Target.objects.filter(id=target.id).update(
            last_seen_at=timezone.now(),
            last_sequence=max(live.last_sequence, sequence),
            agent_id=agent_id or live.agent_id,
            agent_version=display_label(
                Target, "agent_version", envelope.agent_version or live.agent_version
            ),
        )
        if parts > 1:
            waiting = group.filter(
                scan_start=first, scan_parts=parts, status=IngestBatch.Status.WAITING
            )
            if waiting.count() < parts:
                return JsonResponse(_ack(sequence))
            if len(list(waiting.select_for_update().values_list("pk", flat=True))) < parts:
                return JsonResponse(_ack(sequence))
            waiting.update(status=IngestBatch.Status.PENDING)

    try:
        response = await sync_to_async(stage)()
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "55P03":  # lock_not_available
            raise
        response = _err("Target busy; retry upload", status=503)
        response["Retry-After"] = "2"
        return response
    if response is not None:
        return response

    try:
        from config.chancy_app import get_chancy

        from .jobs import _process_job

        await get_chancy().push(_process_job(target.id, agent_id, first))
    except Exception:
        log.exception("Failed to enqueue ingest job; staging row left pending.")

    return JsonResponse(_ack(sequence))


def _ack(sequence: int) -> dict[str, int]:
    return {
        "accepted_sequence": sequence,
        "server_time_unix_micros": int(time.time() * 1_000_000),
    }
