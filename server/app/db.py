"""Running SQL on a Databricks SQL warehouse.

Inside a Databricks App the platform gives the app its own service principal and
databricks-sdk's Config picks it up. Unity Catalog grants decide what it can read and
where it can create cohort tables: give it SELECT on the source tables and CREATE TABLE
on the schema the cohorts go to, nothing more.
"""

import logging
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

from app.config import Settings

log = logging.getLogger(__name__)


class DataSourceError(RuntimeError):
    """The warehouse could not run a statement."""


def databricks_runner(settings: Settings) -> Callable[[str], tuple[list[str], Sequence[Any]]]:
    warehouse = settings.databricks_warehouse_id
    timeout_s = max(1, settings.db_statement_timeout_ms // 1000)
    lock = threading.Lock()
    config: list[Any] = []

    def connect() -> Any:
        from databricks import sql
        from databricks.sdk.core import Config

        if not warehouse:
            raise DataSourceError("DATABRICKS_WAREHOUSE_ID is not set.")
        with lock:
            if not config:
                config.append(Config())
        cfg = config[0]
        host = (cfg.host or "").removeprefix("https://").removeprefix("http://").rstrip("/")
        return sql.connect(
            server_hostname=host,
            http_path=f"/sql/1.0/warehouses/{warehouse}",
            credentials_provider=lambda: cfg.authenticate,
            session_configuration={"STATEMENT_TIMEOUT": str(timeout_s)},
            user_agent_entry="cohort-builder",
        )

    def run(statement: str) -> tuple[list[str], Sequence[Any]]:
        started = time.perf_counter()
        try:
            with connect() as connection, connection.cursor() as cursor:
                cursor.execute(statement)
                columns = [c[0] for c in cursor.description or []]
                rows = [tuple(r) for r in cursor.fetchall()] if cursor.description else []
        except DataSourceError:
            raise
        except Exception as e:
            log.exception("statement failed")
            raise DataSourceError("The SQL warehouse could not run the statement.") from e
        log.info("sql", extra={"ms": round((time.perf_counter() - started) * 1000), "rows": len(rows)})
        return columns, rows

    return run
