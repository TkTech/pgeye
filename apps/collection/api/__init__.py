from importlib import import_module

from ._common import router

for module in (
    "activity",
    "bgwriter",
    "databases",
    "indexes",
    "io",
    "locks",
    "replication",
    "server_config",
    "statements",
    "statistics",
    "storage",
    "table_detail",
    "tables",
    "timeline",
    "timescale",
    "vacuum",
    "xmin",
    "planner",
    "index_recommendations",
):
    import_module(f".{module}", __name__)


__all__ = ["router"]
