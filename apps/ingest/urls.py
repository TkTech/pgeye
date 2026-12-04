from django.urls import path

from . import views

app_name = "ingest"

urlpatterns = [
    path("v1/snapshots", views.snapshots, name="snapshots"),
]
