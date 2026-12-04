from decimal import Decimal
from typing import override

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

DAY_MINUTES = 24 * 60


def signup_plan_id() -> str:
    return settings.PGEYE_DEFAULT_PLAN


class Plan(models.Model):
    """Entitlements shared by organizations assigned to this plan. Blank limits are unlimited."""

    class Billing(models.TextChoices):
        MANUAL = "manual", "Managed separately"
        COMPLIMENTARY = "complimentary", "Complimentary grant"
        STRIPE = "stripe", "Stripe per server"

    slug = models.SlugField(primary_key=True, max_length=64)
    name = models.CharField(max_length=100)
    public = models.BooleanField(default=False, help_text="List this offer on the pricing page.")
    max_targets = models.PositiveIntegerField(null=True, blank=True)
    max_users = models.PositiveIntegerField(null=True, blank=True)
    history_days = models.PositiveIntegerField(
        default=35, validators=[MinValueValidator(1), MaxValueValidator(35)]
    )
    notifications = models.BooleanField(default=True)
    ingest_enabled = models.BooleanField(default=True)
    max_tables = models.PositiveIntegerField(
        null=True, blank=True, help_text="Soft limit per server."
    )
    daily_wire_bytes = models.PositiveBigIntegerField(
        null=True, blank=True, help_text="Soft limit per server over 24 hours."
    )
    billing = models.CharField(max_length=16, choices=Billing, default=Billing.MANUAL)
    monthly_price_usd = models.DecimalField(
        "Monthly price per server (USD)",
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Applies to new checkouts. Existing subscriptions keep their agreed rate.",
    )
    stripe_product_id = models.CharField(
        max_length=128,
        blank=True,
        help_text=(
            "Stripe product for new subscriptions (prod_…). "
            "Team can use the existing configured Stripe price's product."
        ),
    )
    self_serve_upgrade = models.BooleanField(
        default=False, help_text="Allow checkout for the hosted Team subscription."
    )
    duration_days = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1)]
    )
    expires_to = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text="Rules to apply when the assigned term ends.",
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(duration_days__isnull=True, expires_to__isnull=True)
                    | models.Q(
                        duration_days__gt=0, duration_days__isnull=False, expires_to__isnull=False
                    )
                ),
                name="plan_expiry_has_term_and_destination",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @override
    def clean(self) -> None:
        """Validate the price, checkout settings and expiry plan.

        :raises ValidationError: If the price, checkout rules or expiry plan are invalid.
        """
        super().clean()
        if self.billing == self.Billing.COMPLIMENTARY and self.monthly_price_usd is not None:
            raise ValidationError(
                {"monthly_price_usd": "Leave the price blank for a complimentary plan."}
            )
        if self.per_server_billing and self.monthly_price_usd is None:
            raise ValidationError({"monthly_price_usd": "Enter the monthly price for this plan."})
        if self.stripe_product_id and not self.stripe_product_id.startswith("prod_"):
            raise ValidationError(
                {"stripe_product_id": "Enter a Stripe product ID starting with prod_."}
            )
        if self.per_server_billing and self.self_serve_upgrade:
            raise ValidationError("A Stripe-billed plan cannot also offer an upgrade to Team.")
        if self.expires_to is not None and (
            self.expires_to_id == self.pk
            or self.expires_to.duration_days
            or self.expires_to.ingest_enabled
        ):
            raise ValidationError({"expires_to": "Choose a permanent plan with ingest disabled."})
        if (
            self.pk
            and (self.duration_days or self.ingest_enabled)
            and Plan.objects.filter(expires_to_id=self.pk).exists()
        ):
            raise ValidationError(
                "A plan used after expiry must stay permanent with ingest disabled."
            )

    @property
    def per_server_billing(self) -> bool:
        return self.billing == self.Billing.STRIPE

    @property
    def history_minutes(self) -> int:
        return self.history_days * DAY_MINUTES
