from __future__ import annotations

import os
import ssl
import time
from dataclasses import dataclass
from pathlib import Path


SOCKET_CANDIDATES = (
    "/run/mysqld/mysqld.sock",
    "/var/run/mysqld/mysqld.sock",
    "/tmp/mysql.sock",
    "/var/lib/mysql/mysql.sock",
)


class MetricsError(RuntimeError):
    pass


@dataclass(frozen=True)
class MetricSnapshot:
    connections: int
    queries: int
    dirty_pages: int
    uptime_seconds: int
    replication_lag_seconds: int | None
    replication_error: str | None
    transaction_user: str | None
    transaction_time_seconds: int | None
    transaction_sql: str | None
    transaction_error: str | None
    sampled_at: float
    connection_target: str


@dataclass(frozen=True)
class MySQLConnectionSettings:
    host: str
    port: int
    user: str
    password: str
    socket_path: str
    use_ssl: bool = True
    ssl_ca: str | None = None

    @property
    def target(self) -> str:
        return f"{self.host}:{self.port}" if self.host else self.socket_path


def build_server_settings(
    host1: str,
    host2: str,
    *,
    port: int,
    user: str,
    password: str,
    socket_path: str,
    use_ssl: bool,
    ssl_ca: str | None,
) -> tuple[MySQLConnectionSettings, ...]:
    hosts = [host1.strip()]
    if host2.strip():
        hosts.append(host2.strip())
    return tuple(
        MySQLConnectionSettings(
            host=host,
            port=port,
            user=user,
            password=password,
            socket_path=socket_path,
            use_ssl=use_ssl,
            ssl_ca=ssl_ca,
        )
        for host in hosts
    )


class QueriesPerSecond:
    def __init__(self) -> None:
        self._previous: tuple[int, float] | None = None

    def reset(self) -> None:
        self._previous = None

    def update(self, queries: int, sampled_at: float) -> float | None:
        previous = self._previous
        self._previous = (queries, sampled_at)
        if previous is None:
            return None

        previous_queries, previous_time = previous
        elapsed = sampled_at - previous_time
        delta = queries - previous_queries
        if elapsed <= 0 or delta < 0:
            return 0.0
        return delta / elapsed


class ReplicationCatchupEstimator:
    def __init__(self) -> None:
        self._previous: tuple[int, float] | None = None

    def reset(self) -> None:
        self._previous = None

    def update(self, lag_seconds: int | None, sampled_at: float) -> float | None:
        if lag_seconds is None:
            self.reset()
            return None

        previous = self._previous
        self._previous = (lag_seconds, sampled_at)
        if lag_seconds == 0:
            return 0.0
        if previous is None:
            return None

        previous_lag, previous_time = previous
        elapsed = sampled_at - previous_time
        reduction = previous_lag - lag_seconds
        if elapsed <= 0 or reduction <= 0:
            return None
        return lag_seconds * elapsed / reduction


def format_duration(seconds: int) -> str:
    days, remaining = divmod(seconds, 86_400)
    hours, remaining = divmod(remaining, 3_600)
    minutes, secs = divmod(remaining, 60)
    if days:
        return f"{days}d {hours:02}:{minutes:02}"
    clock = f"{hours:02}:{minutes:02}:{secs:02}"
    return clock


def get_socket_path() -> str:
    configured_socket = os.environ.get("MYSQL_SOCKET")
    if configured_socket:
        return configured_socket

    for candidate in SOCKET_CANDIDATES:
        if Path(candidate).exists():
            return candidate

    return SOCKET_CANDIDATES[0]


def _read_replication_lag(
    cursor, mysql_error: type[Exception]
) -> tuple[int | None, str | None]:
    errors = []
    for statement in ("SHOW REPLICA STATUS", "SHOW SLAVE STATUS"):
        try:
            cursor.execute(statement)
            rows = cursor.fetchall()
        except mysql_error as error:
            errors.append(f"{statement}: {error}")
            continue

        if not rows:
            return None, None

        columns = [description[0] for description in cursor.description or ()]
        lag_column = next(
            (name for name in ("Seconds_Behind_Source", "Seconds_Behind_Master") if name in columns),
            None,
        )
        if lag_column is None:
            return None, f"{statement} did not return a replication lag column."

        lag_index = columns.index(lag_column)
        try:
            lags = [int(row[lag_index]) for row in rows]
        except (IndexError, TypeError, ValueError):
            return None, "Replication lag is currently unknown."
        return max(lags), None

    return None, "; ".join(errors)


def _read_longest_transaction(
    cursor, mysql_error: type[Exception]
) -> tuple[str | None, int | None, str | None, str | None]:
    try:
        cursor.execute(
            "SELECT p.USER, "
            "TIMESTAMPDIFF(SECOND, t.trx_started, NOW()), "
            "t.trx_query "
            "FROM information_schema.innodb_trx AS t "
            "LEFT JOIN information_schema.processlist AS p "
            "ON p.ID = t.trx_mysql_thread_id "
            "ORDER BY t.trx_started ASC LIMIT 1"
        )
        row = cursor.fetchone()
    except mysql_error as error:
        return None, None, None, str(error)

    if row is None:
        return None, None, None, None
    try:
        user, duration, query = row
        return (
            str(user) if user is not None else "unknown",
            max(0, int(duration)),
            str(query) if query is not None else None,
            None,
        )
    except (TypeError, ValueError) as error:
        return None, None, None, f"Transaction status returned invalid data: {error}"


def read_metrics(settings: MySQLConnectionSettings) -> MetricSnapshot:
    import pymysql

    connection = None
    try:
        connect_options: dict[str, object] = {
            "user": settings.user,
            "password": settings.password,
            "connect_timeout": 3,
            "read_timeout": 3,
            "write_timeout": 3,
            "autocommit": True,
        }
        if settings.host:
            connect_options.update(
                host=settings.host,
                port=settings.port,
            )
            if settings.use_ssl:
                connect_options["ssl"] = ssl.create_default_context(cafile=settings.ssl_ca)
        else:
            connect_options["unix_socket"] = settings.socket_path

        connection = pymysql.connect(**connect_options)
        with connection.cursor() as cursor:
            cursor.execute(
                "SHOW GLOBAL STATUS "
                "WHERE Variable_name IN ("
                "'Threads_connected', 'Queries', "
                "'Innodb_buffer_pool_pages_dirty', 'Uptime')"
            )
            status = {name: int(value) for name, value in cursor.fetchall()}
            replication_lag, replication_error = _read_replication_lag(
                cursor, pymysql.MySQLError
            )
            transaction_user, transaction_time, transaction_sql, transaction_error = (
                _read_longest_transaction(cursor, pymysql.MySQLError)
            )
    except (pymysql.MySQLError, OSError, ValueError) as error:
        raise MetricsError(f"{settings.target}: {error}") from error
    finally:
        if connection is not None:
            try:
                connection.close()
            except (pymysql.MySQLError, OSError) as error:
                raise MetricsError(
                    f"Unable to close MySQL connection to {settings.target}: {error}"
                ) from error

    required_status = {
        "Threads_connected",
        "Queries",
        "Innodb_buffer_pool_pages_dirty",
        "Uptime",
    }
    missing = required_status - status.keys()
    if missing:
        raise MetricsError(f"MySQL did not return status values: {', '.join(sorted(missing))}")

    return MetricSnapshot(
        connections=status["Threads_connected"],
        queries=status["Queries"],
        dirty_pages=status["Innodb_buffer_pool_pages_dirty"],
        uptime_seconds=status["Uptime"],
        replication_lag_seconds=replication_lag,
        replication_error=replication_error,
        transaction_user=transaction_user,
        transaction_time_seconds=transaction_time,
        transaction_sql=transaction_sql,
        transaction_error=transaction_error,
        sampled_at=time.monotonic(),
        connection_target=settings.target,
    )
