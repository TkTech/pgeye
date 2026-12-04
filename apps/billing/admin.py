from __future__ import annotations

from typing import TYPE_CHECKING, override

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import AnonymousUser

from apps.accounts.allauth import account_user
from apps.accounts.models import Organization

from .models import Customer, Plan, Subscription, UsageDay
from .service import reconcile_targets

if TYPE_CHECKING:
    from django.forms import ModelForm
    from django.http import HttpRequest


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin[Plan]):
    list_display = (
        "name",
        "slug",
        "public",
        "monthly_price_usd",
        "max_targets",
        "max_tables",
        "daily_wire_bytes",
    )
    list_filter = ("public", "billing")
    search_fields = ("name", "slug")
    actions = None

    @override
    def get_readonly_fields(self, request: HttpRequest, obj: Plan | None = None) -> tuple[str, ...]:
        """Protect existing slugs and the billing method of plans in use."""
        if obj and Organization.objects.filter(plan=obj).exists():
            return ("slug", "billing")
        return ("slug",) if obj else ()

    @override
    def has_delete_permission(self, request: HttpRequest, obj: Plan | None = None) -> bool:
        """Protect the built-in plans and the configured signup plan."""
        if obj and obj.pk in {
            "team",
            "trial",
            "self_hosted",
            "inactive",
            "custom",
            settings.PGEYE_DEFAULT_PLAN,
        }:
            return False
        return super().has_delete_permission(request, obj)

    @override
    def save_model(
        self, request: HttpRequest, obj: Plan, form: ModelForm[Plan], change: bool
    ) -> None:
        """Apply new target limits and expiry terms to the organizations on this plan.

        Take each organization lock in primary key order.
        """
        super().save_model(request, obj, form, change)
        if change and {"max_targets", "ingest_enabled", "duration_days", "expires_to"}.intersection(
            form.changed_data
        ):
            orgs = Organization.objects.select_for_update(of=("self",)).select_related(
                "plan__expires_to"
            )
            for org in orgs.filter(plan=obj).order_by("pk").iterator():
                reconcile_targets(
                    org,
                    actor=account_user(request.user)
                    if request.user.is_authenticated and not isinstance(request.user, AnonymousUser)
                    else None,
                )


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin[Customer]):
    list_display = ("organization", "stripe_customer_id", "created_at")
    search_fields = ("organization__slug", "stripe_customer_id")


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin[Subscription]):
    list_display = (
        "organization",
        "status",
        "quantity",
        "current_period_end",
        "cancel_at_period_end",
    )
    list_filter = ("status",)
    search_fields = ("organization__slug", "stripe_subscription_id")


@admin.register(UsageDay)
class UsageDayAdmin(admin.ModelAdmin[UsageDay]):
    list_display = (
        "organization",
        "target",
        "day",
        "wire_bytes",
        "payload_bytes",
        "relation_count",
        "flagged_at",
    )
    list_filter = ("day", "flagged_at")
    search_fields = ("organization__slug", "organization__name")
    readonly_fields = [f.name for f in UsageDay._meta.fields]

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: UsageDay | None = None) -> bool:
        return False
