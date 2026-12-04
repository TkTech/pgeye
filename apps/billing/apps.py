from __future__ import annotations

from typing import TYPE_CHECKING, override

from django.apps import AppConfig

if TYPE_CHECKING:
    from apps.accounts.models import Organization


class BillingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.billing"

    @override
    def ready(self) -> None:
        """Run billing cleanup while the organization still has its Stripe identifiers."""
        from django.db.models.signals import pre_delete

        from apps.accounts.models import Organization

        pre_delete.connect(queue_billing_cancellation, sender=Organization)


def queue_billing_cancellation(
    sender: type[Organization], instance: Organization, using: str, **kwargs: object
) -> None:
    """Preserve Stripe identifiers before the organization and its billing records disappear."""
    from .models import Customer, PendingBillingCancellation, Subscription

    sender.objects.using(using).select_for_update().get(pk=instance.pk)
    customer = Customer.objects.using(using).filter(organization_id=instance.pk)
    subscription = Subscription.objects.using(using).filter(organization_id=instance.pk)
    customer_id = customer.values_list("stripe_customer_id", flat=True).first()
    subscription_id = subscription.values_list("pk", flat=True).first()
    if customer_id or subscription_id:
        PendingBillingCancellation.objects.using(using).get_or_create(
            organization_id=instance.pk,
            defaults={"customer_id": customer_id or "", "subscription_id": subscription_id or ""},
        )
