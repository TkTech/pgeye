from django.contrib.admin.apps import AdminConfig


class PgeyeAdminConfig(AdminConfig):
    default_site = "apps.accounts.admin_site.PgeyeAdminSite"
