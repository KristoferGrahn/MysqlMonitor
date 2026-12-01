import os
import ssl
import sys
import unittest
from dataclasses import replace
from unittest.mock import patch

from mysql_metrics import (
    MetricsError,
    MySQLConnectionSettings,
    QueriesPerSecond,
    ReplicationCatchupEstimator,
    build_server_settings,
    format_duration,
    get_socket_path,
    read_metrics,
)


class QueriesPerSecondTests(unittest.TestCase):
    def test_first_sample_has_no_rate(self) -> None:
        rate = QueriesPerSecond()

        self.assertIsNone(rate.update(100, 10.0))

    def test_calculates_rate_from_counter_delta_and_elapsed_time(self) -> None:
        rate = QueriesPerSecond()
        rate.update(100, 10.0)

        self.assertEqual(rate.update(160, 12.0), 30.0)

    def test_counter_reset_returns_zero_and_starts_new_baseline(self) -> None:
        rate = QueriesPerSecond()
        rate.update(500, 10.0)

        self.assertEqual(rate.update(5, 11.0), 0.0)
        self.assertEqual(rate.update(25, 12.0), 20.0)

    def test_reset_requires_a_new_baseline(self) -> None:
        rate = QueriesPerSecond()
        rate.update(100, 10.0)
        rate.reset()

        self.assertIsNone(rate.update(200, 11.0))


class UptimeFormatTests(unittest.TestCase):
    def test_formats_uptime_with_and_without_days(self) -> None:
        self.assertEqual(format_duration(0), "00:00:00")
        self.assertEqual(format_duration(3661), "01:01:01")
        self.assertEqual(format_duration(90061), "1d 01:01")


class ReplicationCatchupEstimatorTests(unittest.TestCase):
    def test_estimates_eta_from_decreasing_lag(self) -> None:
        estimator = ReplicationCatchupEstimator()

        self.assertIsNone(estimator.update(100, 10.0))
        self.assertEqual(estimator.update(90, 20.0), 90.0)

    def test_returns_no_eta_when_lag_is_stable_or_increasing(self) -> None:
        estimator = ReplicationCatchupEstimator()
        estimator.update(100, 10.0)

        self.assertIsNone(estimator.update(100, 11.0))
        self.assertIsNone(estimator.update(110, 12.0))

    def test_zero_lag_is_caught_up_and_missing_lag_resets_history(self) -> None:
        estimator = ReplicationCatchupEstimator()
        estimator.update(100, 10.0)

        self.assertEqual(estimator.update(0, 11.0), 0.0)
        self.assertIsNone(estimator.update(None, 12.0))
        self.assertIsNone(estimator.update(50, 13.0))


class LocalSocketTests(unittest.TestCase):
    def test_explicit_socket_path_takes_precedence(self) -> None:
        with patch.dict(os.environ, {"MYSQL_SOCKET": "/custom/mysql.sock"}):
            self.assertEqual(get_socket_path(), "/custom/mysql.sock")

    def test_reads_status_over_configured_unix_socket(self) -> None:
        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def execute(self, query):
                self.query = query
                self.description = (
                    [("Seconds_Behind_Source",)]
                    if query == "SHOW REPLICA STATUS"
                    else None
                )

            def fetchall(self):
                if self.query == "SHOW REPLICA STATUS":
                    return [(25,)]
                return [
                    ("Threads_connected", "7"),
                    ("Queries", "120"),
                    ("Innodb_buffer_pool_pages_dirty", "3"),
                    ("Uptime", "1800"),
                ]

            def fetchone(self):
                return ("alice", 75, "UPDATE inventory SET stock = stock - 1")

        class FakeConnection:
            def cursor(self):
                return FakeCursor()

            def close(self):
                return None

        class FakePyMySQL:
            class MySQLError(Exception):
                pass

            @staticmethod
            def connect(**kwargs):
                captured_options.update(kwargs)
                return FakeConnection()

        captured_options = {}
        with (
            patch.dict(sys.modules, {"pymysql": FakePyMySQL}),
        ):
            settings = MySQLConnectionSettings(
                host="",
                port=3306,
                user="monitor",
                password="",
                socket_path="/custom/mysql.sock",
            )
            snapshot = read_metrics(settings)

        self.assertEqual(snapshot.connections, 7)
        self.assertEqual(snapshot.queries, 120)
        self.assertEqual(snapshot.dirty_pages, 3)
        self.assertEqual(snapshot.uptime_seconds, 1800)
        self.assertEqual(snapshot.replication_lag_seconds, 25)
        self.assertIsNone(snapshot.replication_error)
        self.assertEqual(snapshot.transaction_user, "alice")
        self.assertEqual(snapshot.transaction_time_seconds, 75)
        self.assertEqual(snapshot.transaction_sql, "UPDATE inventory SET stock = stock - 1")
        self.assertEqual(snapshot.connection_target, "/custom/mysql.sock")
        self.assertEqual(captured_options["unix_socket"], "/custom/mysql.sock")
        self.assertNotIn("host", captured_options)

    def test_remote_connection_uses_tcp_and_verified_tls(self) -> None:
        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def execute(self, query):
                self.query = query
                self.description = (
                    [("Seconds_Behind_Source",)]
                    if query == "SHOW REPLICA STATUS"
                    else None
                )

            def fetchall(self):
                if self.query == "SHOW REPLICA STATUS":
                    return [(15,)]
                return [
                    ("Threads_connected", "4"),
                    ("Queries", "80"),
                    ("Innodb_buffer_pool_pages_dirty", "12"),
                    ("Uptime", "3600"),
                ]

            def fetchone(self):
                return None

        class FakeConnection:
            def cursor(self):
                return FakeCursor()

            def close(self):
                return None

        class FakePyMySQL:
            class MySQLError(Exception):
                pass

            @staticmethod
            def connect(**kwargs):
                captured_options.update(kwargs)
                return FakeConnection()

        captured_options = {}
        settings = MySQLConnectionSettings(
            host="db.example.test",
            port=3307,
            user="monitor",
            password="secret",
            socket_path="/local/mysql.sock",
        )
        with patch.dict(sys.modules, {"pymysql": FakePyMySQL}):
            snapshot = read_metrics(settings)

        self.assertEqual(snapshot.connection_target, "db.example.test:3307")
        self.assertEqual(captured_options["host"], "db.example.test")
        self.assertEqual(captured_options["port"], 3307)
        self.assertEqual(captured_options["user"], "monitor")
        self.assertEqual(captured_options["password"], "secret")
        self.assertNotIn("unix_socket", captured_options)
        self.assertTrue(captured_options["ssl"].check_hostname)
        self.assertEqual(captured_options["ssl"].verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(snapshot.replication_lag_seconds, 15)

        captured_options.clear()
        settings_without_tls = replace(settings, use_ssl=False)
        with patch.dict(sys.modules, {"pymysql": FakePyMySQL}):
            read_metrics(settings_without_tls)
        self.assertNotIn("ssl", captured_options)

    def test_reports_missing_status_values(self) -> None:
        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def execute(self, query):
                self.query = query
                self.description = None

            def fetchall(self):
                if self.query == "SHOW REPLICA STATUS":
                    return []
                return [
                    ("Threads_connected", "7"),
                    ("Queries", "120"),
                    ("Innodb_buffer_pool_pages_dirty", "3"),
                ]

            def fetchone(self):
                return None

        class FakeConnection:
            def cursor(self):
                return FakeCursor()

            def close(self):
                return None

        class FakePyMySQL:
            class MySQLError(Exception):
                pass

            @staticmethod
            def connect(**_kwargs):
                return FakeConnection()

        with (
            patch.dict(os.environ, {"MYSQL_SOCKET": "/custom/mysql.sock"}),
            patch.dict(sys.modules, {"pymysql": FakePyMySQL}),
        ):
            settings = MySQLConnectionSettings(
                host="",
                port=3306,
                user="monitor",
                password="",
                socket_path="/custom/mysql.sock",
            )
            with self.assertRaisesRegex(MetricsError, "Uptime"):
                read_metrics(settings)

    def test_builds_two_server_settings_with_shared_credentials(self) -> None:
        settings = build_server_settings(
            " db-a.example.test ",
            " db-b.example.test ",
            port=3307,
            user="monitor",
            password="secret",
            socket_path="/tmp/mysql.sock",
            use_ssl=False,
            ssl_ca=None,
        )

        self.assertEqual(len(settings), 2)
        self.assertEqual([server.host for server in settings], [
            "db-a.example.test",
            "db-b.example.test",
        ])
        self.assertEqual({server.port for server in settings}, {3307})
        self.assertEqual({server.user for server in settings}, {"monitor"})
        self.assertEqual({server.password for server in settings}, {"secret"})
        self.assertEqual({server.use_ssl for server in settings}, {False})

    def test_blank_second_host_keeps_single_server_and_blank_first_uses_socket(self) -> None:
        settings = build_server_settings(
            "",
            " ",
            port=3306,
            user="monitor",
            password="",
            socket_path="/tmp/mysql.sock",
            use_ssl=True,
            ssl_ca=None,
        )

        self.assertEqual(len(settings), 1)
        self.assertEqual(settings[0].host, "")
        self.assertEqual(settings[0].target, "/tmp/mysql.sock")

    def test_falls_back_to_legacy_replication_status(self) -> None:
        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def execute(self, query):
                self.query = query
                if query == "SHOW REPLICA STATUS":
                    raise FakePyMySQL.MySQLError("unsupported statement")
                self.description = (
                    [("Seconds_Behind_Master",)]
                    if query == "SHOW SLAVE STATUS"
                    else None
                )

            def fetchall(self):
                if self.query == "SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected', 'Queries', 'Innodb_buffer_pool_pages_dirty', 'Uptime')":
                    return [
                        ("Threads_connected", "7"),
                        ("Queries", "120"),
                        ("Innodb_buffer_pool_pages_dirty", "3"),
                        ("Uptime", "1800"),
                    ]
                if self.query == "SHOW SLAVE STATUS":
                    return [(45,)]
                return []

            def fetchone(self):
                return None

        class FakeConnection:
            def cursor(self):
                return FakeCursor()

            def close(self):
                return None

        class FakePyMySQL:
            class MySQLError(Exception):
                pass

            @staticmethod
            def connect(**_kwargs):
                return FakeConnection()

        settings = MySQLConnectionSettings(
            host="replica.example.test",
            port=3306,
            user="monitor",
            password="",
            socket_path="/local/mysql.sock",
        )
        with patch.dict(sys.modules, {"pymysql": FakePyMySQL}):
            snapshot = read_metrics(settings)

        self.assertEqual(snapshot.replication_lag_seconds, 45)
        self.assertIsNone(snapshot.replication_error)

    def test_transaction_permission_error_preserves_other_metrics(self) -> None:
        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def execute(self, query):
                self.query = query
                self.description = (
                    [("Seconds_Behind_Source",)]
                    if query == "SHOW REPLICA STATUS"
                    else None
                )

            def fetchall(self):
                if self.query == "SHOW REPLICA STATUS":
                    return []
                return [
                    ("Threads_connected", "7"),
                    ("Queries", "120"),
                    ("Innodb_buffer_pool_pages_dirty", "3"),
                    ("Uptime", "1800"),
                ]

            def fetchone(self):
                raise FakePyMySQL.MySQLError("PROCESS privilege required")

        class FakeConnection:
            def cursor(self):
                return FakeCursor()

            def close(self):
                return None

        class FakePyMySQL:
            class MySQLError(Exception):
                pass

            @staticmethod
            def connect(**_kwargs):
                return FakeConnection()

        settings = MySQLConnectionSettings(
            host="replica.example.test",
            port=3306,
            user="monitor",
            password="",
            socket_path="/local/mysql.sock",
        )
        with patch.dict(sys.modules, {"pymysql": FakePyMySQL}):
            snapshot = read_metrics(settings)

        self.assertEqual(snapshot.connections, 7)
        self.assertEqual(snapshot.transaction_error, "PROCESS privilege required")


if __name__ == "__main__":
    unittest.main()
