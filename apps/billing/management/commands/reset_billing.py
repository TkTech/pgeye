from __future__ import annotations

from typing import TYPE_CHECKING, override

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from apps.accounts.models import Organization
from apps.billing import gateway
from apps.billing.models import Customer, Subscription
from apps.billing.service import set_plan

if TYPE_CHECKING:
    pass


class Command(BaseCommand):
    help = "Reset an org's billing to a new Team trial (dev/test only)."

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("org_slug")
        parser.add_argument(
            "--keep-stripe",
            action="store_true",
            help="Skip remote cancellation; only reset local state.",
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Reset local billing records and optionally cancel the organization's Stripe
        subscriptions.
        """
        try:
            org = Organization.objects.get(slug=options["org_slug"])
        except Organization.DoesNotExist as exc:
            raise CommandError(f"No organization with slug {options['org_slug']!r}.") from exc

        customer = Customer.objects.filter(organization=org).first()
        if customer and gateway.is_configured() and not options["keep_stripe"]:
            for sub in gateway.list_customer_subscriptions(customer.stripe_customer_id):
                if sub.get("status") not in {"canceled", "incomplete_expired"}:
                    gateway.cancel_subscription_now(sub["id"])
                    self.stdout.write(f"Canceled Stripe subscription {sub['id']}.")

        subs_deleted, _ = Subscription.objects.filter(organization=org).delete()
        customers_deleted, _ = Customer.objects.filter(organization=org).delete()
        # The webhook ledger is shared across organizations and must survive a billing reset.
        org.plan_started_at = timezone.now()
        org.save(update_fields=["plan_started_at"])
        set_plan(org, "trial")

        self.stdout.write(
            self.style.SUCCESS(
                f"Reset {org.slug}: plan=trial, removed {subs_deleted} subscription "
                f"mirror(s), {customers_deleted} customer link(s). Targets reconciled."
            )
        )
