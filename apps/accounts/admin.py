from __future__ import annotations

from typing import TYPE_CHECKING, override

import stripe
from allauth.socialaccount.models import SocialAccount
from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import (
    AdminPasswordChangeForm,
    ReadOnlyPasswordHashField,
)
from django.db import transaction

from apps.billing import gateway
from apps.billing.models import Customer, Subscription
from apps.billing.service import TERMINAL_STATUSES, set_plan

from .models import (
    Invitation,
    Membership,
    Organization,
    User,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django.forms import BaseForm
    from django.http import HttpRequest

    from apps.billing.models import Plan


class UserCreationForm(forms.ModelForm[User]):
    """Lets staff create users from the admin. Two password fields verify the
    operator typed it right; bypasses the user-facing signup flow entirely."""

    password1 = forms.CharField(label="Password", widget=forms.PasswordInput)
    password2 = forms.CharField(label="Password (again)", widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ("email", "full_name", "locale")

    def clean_password2(self) -> str | None:
        """Require the confirmation to match the new password."""
        p1 = self.cleaned_data.get("password1")
        p2 = self.cleaned_data.get("password2")
        if p1 and p2 and p1 != p2:
            raise forms.ValidationError("Passwords don't match.")
        return p2

    @override
    def save(self, commit: bool = True) -> User:
        """Hash the password before saving the user."""
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class UserChangeForm(forms.ModelForm[User]):
    """Edit form for an existing user. Surfaces the (hashed) password as
    read-only so the admin shows it exists without letting it be edited
    inline - password changes go through the dedicated change-password view."""

    password = ReadOnlyPasswordHashField()

    class Meta:
        model = User
        fields = (
            "email",
            "password",
            "full_name",
            "locale",
            "is_active",
            "is_staff",
            "is_superuser",
            "groups",
            "user_permissions",
        )


@admin.register(User)
class UserAdmin(DjangoUserAdmin[User]):  # pyrefly: ignore[bad-specialization]
    """Django supports our custom user forms. django-stubs bounds UserAdmin to AbstractUser."""

    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm
    ordering = ("email",)
    list_display = (
        "email",
        "full_name",
        "is_active",
        "is_staff",
        "is_superuser",
        "created_at",
    )
    list_filter = ("is_active", "is_staff", "is_superuser")
    search_fields = ("email", "full_name")
    readonly_fields = ("id", "created_at", "last_login")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Profile", {"fields": ("full_name", "locale")}),
        (
            "Permissions",
            {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        ("Metadata", {"fields": ("id", "last_login", "created_at")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "full_name", "password1", "password2"),
            },
        ),
    )
    filter_horizontal = ("groups", "user_permissions")


class MembershipInline(admin.TabularInline[Membership, Organization]):
    model = Membership
    extra = 0
    autocomplete_fields = ("user",)
    fields = ("user", "role", "created_at")
    readonly_fields = ("created_at",)


class OrganizationPlanForm(forms.ModelForm[Organization]):
    def clean_plan(self) -> Plan:
        """Check Stripe before staff change an organization's plan.

        Check open sessions first. If checkout finishes between the two Stripe calls,
        the subscription check can still catch it.

        :raises forms.ValidationError: If billing is ongoing or Stripe cannot confirm its state.
        """
        plan = self.cleaned_data["plan"]
        if self.instance._state.adding or "plan" not in self.changed_data:
            return plan

        org = Organization.objects.select_for_update().get(pk=self.instance.pk)
        customer = Customer.objects.filter(organization=org).first()
        if customer:
            if not gateway.is_configured():
                raise forms.ValidationError(
                    "Configure Stripe to verify this organization's billing."
                )
            try:
                if next(gateway.open_subscription_checkouts(customer.stripe_customer_id), None):
                    raise forms.ValidationError(
                        "An open Stripe checkout can still start a subscription. "
                        "Expire it in Stripe or wait for it to expire before changing plans."
                    )
                subs = gateway.list_customer_subscriptions(customer.stripe_customer_id)
                ongoing = any(sub.get("status") not in TERMINAL_STATUSES for sub in subs)
            except stripe.StripeError as exc:
                raise forms.ValidationError(
                    "Stripe could not verify billing. Retry the plan change."
                ) from exc
        else:
            ongoing = (
                Subscription.objects.filter(organization=org)
                .exclude(status__in=TERMINAL_STATUSES)
                .exists()
            )
        if ongoing:
            raise forms.ValidationError(
                "End the existing Stripe subscription before assigning another plan."
            )
        return plan


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin[Organization]):
    form = OrganizationPlanForm
    list_display = ("name", "slug", "plan", "member_count", "created_at", "created_by")
    list_filter = ("plan",)
    search_fields = ("name", "slug")
    readonly_fields = ("id", "created_at", "plan_started_at")
    prepopulated_fields = {"slug": ("name",)}
    autocomplete_fields = ("created_by",)
    inlines = [MembershipInline]

    @override
    def get_readonly_fields(
        self, request: HttpRequest, obj: Organization | None = None
    ) -> list[str] | tuple[str, ...]:
        """Freeze the slug once SAML uses it as a provider identifier."""
        fields = super().get_readonly_fields(request, obj)
        if (
            obj
            and hasattr(obj, "sso_config")
            and (
                obj.sso_config.idp_entity_id
                or SocialAccount.objects.filter(provider=f"saml_{obj.slug}").exists()
            )
        ):
            return (*fields, "slug")
        return fields

    @override
    def get_prepopulated_fields(
        self, request: HttpRequest, obj: Organization | None = None
    ) -> dict[str, Sequence[str]]:
        """Stop deriving the slug from the name once the slug becomes read-only."""
        if "slug" in self.get_readonly_fields(request, obj):
            return {}
        return super().get_prepopulated_fields(request, obj)

    @transaction.atomic
    @override
    def save_model(
        self, request: HttpRequest, obj: Organization, form: BaseForm, change: bool
    ) -> None:
        """Apply the plan change under the organization lock.

        Preserve the current term start if the plan changed while the form was open.
        """
        requested_plan = obj.plan_id
        if change:
            obj.plan_id, obj.plan_started_at = (
                Organization.objects.select_for_update()
                .values_list("plan", "plan_started_at")
                .get(pk=obj.pk)
            )
        else:
            obj.plan_id = requested_plan
        super().save_model(request, obj, form, change)
        if "plan" in form.changed_data or not change:
            set_plan(
                obj, requested_plan, actor=request.user if isinstance(request.user, User) else None
            )

    @admin.display(description="Members", ordering="memberships__count")
    def member_count(self, obj: Organization) -> int:
        return obj.memberships.count()


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin[Membership]):
    list_display = ("user", "organization", "role", "created_at")
    list_filter = ("role",)
    search_fields = ("user__email", "organization__name", "organization__slug")
    autocomplete_fields = ("user", "organization")
    readonly_fields = ("id", "created_at")


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin[Invitation]):
    list_display = (
        "email",
        "organization",
        "role",
        "created_at",
        "expires_at",
        "accepted_at",
        "revoked_at",
    )
    list_filter = ("role", "accepted_at", "revoked_at")
    search_fields = ("email", "organization__name", "organization__slug")
    autocomplete_fields = ("organization", "invited_by", "accepted_by")
    readonly_fields = ("id", "token_hash", "created_at", "accepted_at", "revoked_at")
