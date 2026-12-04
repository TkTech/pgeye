from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.accounts.models import Organization
from apps.audit.models import AuditLogEntry
from apps.billing import gateway
from apps.billing.jobs import _reconcile_quantities_sync
from apps.billing.models import Subscription
from apps.targets.models import Target, generate_ingest_token

if TYPE_CHECKING:
    from types import SimpleNamespace

    from pytest_django.fixtures import SettingsWrapper


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Configured gateway whose quantity pushes are recorded, not sent."""
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(gateway, "is_configured", lambda: True)

    def record(subscription_id: str, quantity: int) -> None:
        calls.append((subscription_id, quantity))

    monkeypatch.setattr(gateway, "set_subscription_quantity", record)
    return calls


def _org(plan: str) -> Organization:
    suffix = uuid4().hex[:6]
    return Organization.objects.create(name=f"Org {suffix}", slug=f"org-{suffix}", plan_id=plan)


def _add_targets(org: Organization, count: int, *, status: str = Target.Status.PENDING) -> None:
    """Create the requested number of billable targets in the organization."""
    for i in range(count):
        _, digest = generate_ingest_token()
        Target.objects.create(
            organization=org, name=f"t-{status}-{i}", ingest_token_hash=digest, status=status
        )


def test_rollup_counts_live_relations_not_stale_schema_rows(transactional_db: None) -> None:
    """Leave an old schema row in place after the relation stops reporting."""
    import datetime as dt

    from django.utils import timezone

    from apps.billing.jobs import _rollup_sync
    from apps.billing.models import UsageDay
    from apps.collection.models import RelationSchemaSnapshot
    from apps.ingest.models import IngestBatch
    from tests.seeds import seed_table_state

    org = _org("team")
    _, digest = generate_ingest_token()
    target = Target.objects.create(organization=org, name="t", ingest_token_hash=digest)

    now = timezone.now()
    IngestBatch.objects.create(
        target=target, sequence=1, payload=b"x", payload_size=1, wire_size=1, received_at=now
    )
    for rel in ("users", "orders"):
        seed_table_state(target, database="app", relation=rel, at=now)
    RelationSchemaSnapshot.objects.create(
        target=target,
        sampled_at=now - dt.timedelta(days=30),
        database="app",
        schema="public",
        relation="gone",
        columns=[],
    )

    _rollup_sync()

    usage = UsageDay.objects.get(target=target, day=now.date())
    assert usage.relation_count == 2


def test_ensure_customer_dedupes_with_an_idempotency_key(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated checkout attempts share one Stripe customer and one local record."""
    from types import SimpleNamespace

    from apps.billing import gateway
    from apps.billing.models import Customer

    org = _org("trial")
    calls = []

    def _create(
        params: dict[str, object] | None = None, options: dict[str, str] | None = None
    ) -> SimpleNamespace:
        calls.append(options)
        return SimpleNamespace(id="cus_123")

    client = SimpleNamespace(v1=SimpleNamespace(customers=SimpleNamespace(create=_create)))
    monkeypatch.setattr(gateway, "_client", lambda: client)

    c1 = gateway.ensure_customer(org, email="a@b.com")
    c2 = gateway.ensure_customer(org, email="a@b.com")

    assert c1.stripe_customer_id == "cus_123"
    assert c2.pk == c1.pk
    assert Customer.objects.filter(organization=org).count() == 1
    assert calls == [{"idempotency_key": f"pgeye-customer-{org.id}"}]


def test_reconcile_converges_quantity_and_audits(
    transactional_db: None, recorder: list[tuple[str, int]]
) -> None:
    """Change the local target count and check both Stripe quantity and its audit record."""
    org = _org("team")
    Subscription.objects.create(
        stripe_subscription_id="sub_test", organization=org, status="active", quantity=1
    )
    _add_targets(org, 3)
    _add_targets(org, 1, status=Target.Status.DISABLED)  # disabled: not billed

    _reconcile_quantities_sync()

    assert recorder == [("sub_test", 3)]
    assert Subscription.objects.get(pk="sub_test").quantity == 3
    entry = AuditLogEntry.objects.get(action="billing.quantity_changed")
    assert entry.organization_id == org.id
    assert entry.metadata == {"previous_quantity": 1, "new_quantity": 3}


def test_reconcile_second_run_makes_no_further_calls(
    transactional_db: None, recorder: list[tuple[str, int]]
) -> None:
    org = _org("team")
    Subscription.objects.create(
        stripe_subscription_id="sub_test", organization=org, status="active", quantity=1
    )
    _add_targets(org, 3)

    _reconcile_quantities_sync()
    _reconcile_quantities_sync()

    assert len(recorder) == 1
    assert AuditLogEntry.objects.filter(action="billing.quantity_changed").count() == 1


def test_reconcile_skips_trial_subscriptions(
    transactional_db: None, recorder: list[tuple[str, int]]
) -> None:
    """Quantity reconciliation skips trial plans even when a local subscription exists."""
    org = _org("trial")
    Subscription.objects.create(
        stripe_subscription_id="sub_free", organization=org, status="active", quantity=1
    )
    _add_targets(org, 2)

    _reconcile_quantities_sync()

    assert recorder == []
    assert Subscription.objects.get(pk="sub_free").quantity == 1
    assert not AuditLogEntry.objects.filter(action="billing.quantity_changed").exists()


def test_reconcile_skips_non_paid_subscription_statuses(
    transactional_db: None, recorder: list[tuple[str, int]]
) -> None:
    org = _org("team")
    Subscription.objects.create(
        stripe_subscription_id="sub_ended", organization=org, status="canceled", quantity=1
    )
    _add_targets(org, 3)

    _reconcile_quantities_sync()

    assert recorder == []
    assert Subscription.objects.get(pk="sub_ended").quantity == 1


def test_reconcile_noop_when_gateway_unconfigured(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    push = Mock()
    monkeypatch.setattr(gateway, "set_subscription_quantity", push)
    org = _org("team")
    Subscription.objects.create(
        stripe_subscription_id="sub_off", organization=org, status="active", quantity=1
    )
    _add_targets(org, 3)

    _reconcile_quantities_sync()

    push.assert_not_called()
    assert Subscription.objects.get(pk="sub_off").quantity == 1


def test_reconcile_continues_after_one_stripe_failure(
    transactional_db: None,
    recorder: list[tuple[str, int]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Fail one customer's Stripe update while reconciling several organizations."""
    import stripe

    for sub_id in ("sub_a", "sub_b"):
        org = _org("team")
        Subscription.objects.create(
            stripe_subscription_id=sub_id,
            organization=org,
            status="active",
            quantity=2,
        )

    def push(sub_id: str, quantity: int) -> None:
        """Record each attempted quantity change and fail the first call."""
        recorder.append((sub_id, quantity))
        if len(recorder) == 1:
            raise stripe.APIConnectionError("test gateway failure")

    monkeypatch.setattr(gateway, "set_subscription_quantity", push)
    with pytest.raises(stripe.APIConnectionError):
        _reconcile_quantities_sync()
    assert len(recorder) == 2
    failed, updated = (Subscription.objects.get(pk=sub_id) for sub_id, _ in recorder)
    assert failed.quantity == 2
    assert updated.quantity == 1
    assert str(failed.organization_id) in caplog.text


def test_org_deletion_keeps_billing_cleanup_until_stripe_succeeds(
    organization: Organization, monkeypatch: pytest.MonkeyPatch, settings: SettingsWrapper
) -> None:
    """Delete the organization first and retry remote cancellation from its saved identifiers."""
    from django.db import transaction

    from apps.accounts.models import Organization
    from apps.billing import gateway, jobs
    from apps.billing.models import Customer, PendingBillingCancellation

    settings.STRIPE_SECRET_KEY = "test"
    Customer.objects.create(organization=organization, stripe_customer_id="cus_deleted")
    org_id = organization.pk
    with transaction.atomic():
        Organization.objects.filter(pk=org_id).delete()
        transaction.set_rollback(True)
    assert not PendingBillingCancellation.objects.exists()

    Organization.objects.filter(pk=org_id).delete()
    pending = PendingBillingCancellation.objects.get()
    assert pending.customer_id == "cus_deleted"
    calls = []

    def cancel(customer_id: str, subscription_id: str) -> None:
        """Fail cancellation once so the test can retry against the saved customer ID."""
        calls.append(customer_id)
        if len(calls) == 1:
            raise RuntimeError("Stripe unavailable")

    monkeypatch.setattr(gateway, "cancel_deleted_org_billing", cancel)
    with pytest.raises(RuntimeError):
        jobs.cancel_deleted_org_subscriptions()
    assert PendingBillingCancellation.objects.filter(pk=pending.pk).exists()
    jobs.cancel_deleted_org_subscriptions()
    assert calls == ["cus_deleted", "cus_deleted"]
    assert not PendingBillingCancellation.objects.exists()


def test_deleted_org_expires_open_checkouts_then_cancels_live_subscriptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Include open checkout sessions and existing subscriptions in deletion cleanup."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    client = Mock()
    v1 = client.v1
    sessions = v1.checkout.sessions
    sessions.list.return_value.auto_paging_iter.return_value = [
        SimpleNamespace(id="cs_pending", mode="subscription")
    ]
    v1.subscriptions.list.return_value.auto_paging_iter.return_value = [
        SimpleNamespace(id="sub_unpaid", status="unpaid"),
        SimpleNamespace(id="sub_old", status="canceled"),
    ]
    monkeypatch.setattr(gateway, "_client", lambda: client)
    gateway.cancel_deleted_org_billing("cus_gone", "")
    sessions.list.assert_called_once_with(params={"customer": "cus_gone", "status": "open"})
    sessions.expire.assert_called_once_with("cs_pending")
    v1.subscriptions.list.assert_called_once_with(params={"customer": "cus_gone", "status": "all"})
    v1.subscriptions.cancel.assert_called_once_with("sub_unpaid")
