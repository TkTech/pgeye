from __future__ import annotations

from ninja import NinjaAPI
from ninja.security import django_auth

from apps.accounts.api import router as accounts_router
from apps.accounts.invitations_api import public_router as invitations_public_router
from apps.accounts.invitations_api import router as invitations_router
from apps.accounts.members_api import router as members_router
from apps.accounts.org_api import router as org_router
from apps.accounts.sso_api import router as sso_router
from apps.advisors.api import router as advisors_router
from apps.audit.api import router as audit_router
from apps.billing.api import router as billing_router
from apps.collection.api import router as collection_router
from apps.notifications.api import router as notifications_router
from apps.targets.api import router as targets_router

api = NinjaAPI(
    title="pgeye API",
    version="1.0.0",
    auth=django_auth,
)

api.add_router("/auth", accounts_router, tags=["auth"])
api.add_router("/targets", targets_router, tags=["targets"])
api.add_router("/collection", collection_router, tags=["collection"])
for _orgs_router in (sso_router, org_router, members_router, invitations_router):
    api.add_router("/orgs", _orgs_router, tags=["orgs"])
api.add_router("/invitations", invitations_public_router, tags=["invitations"])
api.add_router("/audit", audit_router, tags=["audit"])
api.add_router("/billing", billing_router, tags=["billing"])
api.add_router("/advisors", advisors_router, tags=["advisors"])
api.add_router("/notifications", notifications_router, tags=["notifications"])

__all__ = ["api", "django_auth"]
