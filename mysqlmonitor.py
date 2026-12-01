from __future__ import annotations

import argparse
import getpass
import math
import os
import queue
import threading
import time
import tkinter as tk
from dataclasses import dataclass, field
from datetime import datetime

from mysql_metrics import (
    MetricSnapshot,
    MetricsError,
    MySQLConnectionSettings,
    QueriesPerSecond,
    ReplicationCatchupEstimator,
    build_server_settings,
    format_duration,
    get_socket_path,
    read_metrics,
)
from screensaver import NetWareScreensaver


BACKGROUND = "#0000ff"
PANEL = "#0000ff"
CARD = "#0000ff"
EDGE = "#ffffff"
CYAN = "#00ffff"
WHITE = "#ffffff"
MUTED = "#c6c3c6"
CONNECTED = "#0000ff"
ERROR = "#ffff00"
YELLOW = "#ffff00"
FONT = "TkFixedFont"


@dataclass(eq=False)
class ServerMonitor:
    server_id: str
    settings: MySQLConnectionSettings
    status_row: tk.Frame
    target_label: tk.Label
    status_dot: tk.Canvas
    status_light: int
    status_label: tk.Label
    metric_values: dict[str, tk.Label]
    transaction_user_label: tk.Label
    transaction_time_label: tk.Label
    transaction_sql: tk.Text
    message_label: tk.Label
    rate: QueriesPerSecond = field(default_factory=QueriesPerSecond)
    catchup_estimator: ReplicationCatchupEstimator = field(
        default_factory=ReplicationCatchupEstimator
    )
    current_qps: float | None = None
    current_replication_lag: int | None = None
    current_catchup_seconds: float | None = None
    poll_in_flight: bool = False
    poll_after_id: str | None = None
    worker: threading.Thread | None = None


class MysqlMonitor:
    def __init__(
        self,
        root: tk.Tk,
        host1: str | None = None,
        host2: str | None = None,
    ) -> None:
        self.root = root
        self.results: queue.Queue[
            tuple[ServerMonitor, MetricSnapshot | None, str | None]
        ] = queue.Queue()
        self.workers: set[threading.Thread] = set()
        self.servers: list[ServerMonitor] = []
        self.closed = False
        self.idle_after_id: str | None = None
        self.screensaver: NetWareScreensaver | None = None
        self.screensaver_started_at = 0.0
        self.host1_var = tk.StringVar(
            value=os.environ.get("MYSQL_HOST", "") if host1 is None else host1
        )
        self.host2_var = tk.StringVar(
            value=os.environ.get("MYSQL_HOST_2", "") if host2 is None else host2
        )
        self.port_var = tk.StringVar(value=os.environ.get("MYSQL_PORT", "3306"))
        self.user_var = tk.StringVar(value=os.environ.get("MYSQL_USER") or getpass.getuser())
        self.password_var = tk.StringVar(value=os.environ.get("MYSQL_PASSWORD", ""))
        self.ssl_var = tk.BooleanVar(value=True)
        self.screensaver_timeout_var = tk.StringVar(
            value=os.environ.get("MYSQL_SCREENSAVER_SECONDS", "60")
        )
        self._build_window()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.bind_all("<KeyPress>", self._handle_user_activity, add="+")
        self.root.bind_all("<ButtonPress>", self._handle_user_activity, add="+")
        self.root.bind_all("<Motion>", self._handle_user_activity, add="+")
        self._connect_servers()
        self.root.after(100, self._check_results)
        self._reset_idle_timer()

    def _build_window(self) -> None:
        self.root.title("MysqlMonitor")
        self.root.geometry("1440x900")
        self.root.minsize(1040, 760)
        self.root.configure(bg=BACKGROUND)

        container = tk.Frame(self.root, bg=BACKGROUND, padx=24, pady=20)
        container.pack(fill="both", expand=True)
        for column in range(3):
            container.grid_columnconfigure(column, weight=1)

        header = tk.Frame(container, bg=CYAN, padx=18, pady=14)
        header.grid(row=0, column=0, columnspan=3, sticky="ew")
        tk.Label(
            header,
            text="MYSQLMONITOR",
            font=(FONT, 18, "bold"),
            fg=BACKGROUND,
            bg=header["bg"],
        ).pack(side="left")
        tk.Label(
            header,
            text="  MYSQL SERVER MONITOR",
            font=(FONT, 9),
            fg=BACKGROUND,
            bg=header["bg"],
        ).pack(side="left", pady=(5, 0))
        tk.Button(
            header,
            text="EXIT",
            font=(FONT, 9, "bold"),
            fg=CYAN,
            bg=BACKGROUND,
            activeforeground=BACKGROUND,
            activebackground=WHITE,
            relief="flat",
            padx=12,
            pady=5,
            command=self._close,
        ).pack(side="right")

        self._create_connection_form(container)

        tk.Label(
            container,
            text="SERVER OVERVIEW",
            font=(FONT, 11, "bold"),
            fg=WHITE,
            bg=BACKGROUND,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(18, 4))
        tk.Label(
            container,
            text="Live metrics for each configured MySQL server",
            font=(FONT, 9),
            fg=MUTED,
            bg=BACKGROUND,
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(0, 10))

        self.metrics_dashboard = tk.Frame(container, bg=BACKGROUND)
        self.metrics_dashboard.grid(row=4, column=0, columnspan=3, sticky="nsew")
        for column in range(3):
            self.metrics_dashboard.grid_columnconfigure(
                column, weight=1, uniform="metric-groups"
            )
        for row in range(2):
            self.metrics_dashboard.grid_rowconfigure(row, weight=1)
        self.metric_rows: dict[str, tk.Frame] = {}
        self.metric_empty_labels: dict[str, tk.Label] = {}
        metric_groups = (
            ("uptime", "MYSQL UPTIME", "Time since server startup"),
            ("connections", "ACTIVE CONNECTIONS", "Global Threads_connected"),
            ("qps", "QUERIES PER SECOND", "Queries counter rate"),
            ("dirty_pages", "DIRTY INNODB PAGES", "Buffer pool dirty pages"),
            ("replication_lag", "REPLICATION LAG", "Seconds behind source/master"),
            ("catchup", "CATCH-UP ESTIMATE", "ETA while replication lag is falling"),
        )
        for index, (key, title, detail) in enumerate(metric_groups):
            self.metric_rows[key], self.metric_empty_labels[key] = self._create_metric_group(
                self.metrics_dashboard,
                title,
                detail,
                index // 3,
                index % 3,
            )

        self.status_group = self._create_server_group(
            container, 5, "SERVER STATUS"
        )
        self.status_rows_frame = tk.Frame(self.status_group, bg=PANEL)
        self.status_rows_frame.pack(fill="x", expand=True, padx=8, pady=(0, 8))

        self.transaction_group = self._create_server_group(
            container, 6, "LONGEST RUNNING INNODB TRANSACTIONS"
        )
        self.transaction_rows_frame = tk.Frame(self.transaction_group, bg=PANEL)
        self.transaction_rows_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        container.grid_rowconfigure(4, weight=1)

        self.form_message_label = tk.Label(
            container,
            text="Each server refreshes independently.",
            font=(FONT, 9),
            fg=MUTED,
            bg=BACKGROUND,
            anchor="w",
            justify="left",
            wraplength=1380,
        )
        self.form_message_label.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        tk.Label(
            container,
            text="MYSQLMONITOR  /  UP TO TWO ACTIVE INSTANCES",
            font=(FONT, 8),
            fg="#000000",
            bg=MUTED,
            anchor="w",
            padx=10,
            pady=6,
        ).grid(row=8, column=0, columnspan=3, sticky="ew", pady=(16, 0))

    def _create_connection_form(self, parent: tk.Frame) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=EDGE, highlightthickness=1)
        panel.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(16, 0))
        for column, weight in enumerate((3, 3, 1, 2, 2, 0)):
            panel.grid_columnconfigure(column, weight=weight)

        tk.Label(
            panel,
            text="CONNECT TO UP TO TWO SERVERS  /  SHARED CREDENTIALS",
            font=(FONT, 9, "bold"),
            fg=CYAN,
            bg=PANEL,
            anchor="w",
        ).grid(row=0, column=0, columnspan=5, sticky="ew", padx=12, pady=(10, 4))
        tk.Checkbutton(
            panel,
            text="USE TLS",
            variable=self.ssl_var,
            font=(FONT, 8, "bold"),
            fg=CYAN,
            bg=PANEL,
            activeforeground=WHITE,
            activebackground=PANEL,
            selectcolor=BACKGROUND,
            highlightthickness=0,
        ).grid(row=0, column=5, sticky="e", padx=12, pady=(8, 2))

        fields = (
            ("HOST 1 (blank = socket)", self.host1_var, 22, ""),
            ("HOST 2 (optional)", self.host2_var, 22, ""),
            ("PORT", self.port_var, 7, ""),
            ("SHARED USER", self.user_var, 16, ""),
            ("SHARED PASSWORD", self.password_var, 16, "*"),
        )
        for column, (label, variable, width, mask) in enumerate(fields):
            field = tk.Frame(panel, bg=PANEL)
            field.grid(
                row=1,
                column=column,
                sticky="ew",
                padx=(12 if column == 0 else 6, 6),
                pady=(2, 12),
            )
            field.grid_columnconfigure(0, weight=1)
            tk.Label(
                field, text=label, font=(FONT, 8), fg=MUTED, bg=PANEL, anchor="w"
            ).grid(row=0, column=0, sticky="ew", pady=(0, 4))
            tk.Entry(
                field,
                textvariable=variable,
                width=width,
                show=mask,
                font=(FONT, 9),
                fg=WHITE,
                bg=BACKGROUND,
                insertbackground=CYAN,
                relief="flat",
                highlightbackground=EDGE,
                highlightcolor=CYAN,
                highlightthickness=1,
            ).grid(row=1, column=0, sticky="ew", ipady=5)

        self.connect_button = tk.Button(
            panel,
            text="CONNECT",
            font=(FONT, 9, "bold"),
            fg=BACKGROUND,
            bg=CYAN,
            activeforeground=BACKGROUND,
            activebackground=WHITE,
            relief="flat",
            padx=14,
            pady=6,
            command=self._connect_servers,
        )
        self.connect_button.grid(row=1, column=5, padx=(8, 12), pady=(18, 12), sticky="ew")

        tk.Label(
            panel,
            text="SCREENSAVER AFTER (SEC)",
            font=(FONT, 8),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
        ).grid(row=2, column=0, sticky="w", padx=12, pady=(0, 10))
        screensaver_timeout = tk.Spinbox(
            panel,
            from_=0,
            to=3600,
            increment=5,
            textvariable=self.screensaver_timeout_var,
            width=8,
            font=(FONT, 9),
            fg=WHITE,
            bg=BACKGROUND,
            buttonbackground=CYAN,
            insertbackground=CYAN,
            relief="flat",
            highlightbackground=EDGE,
            highlightcolor=CYAN,
            highlightthickness=1,
            command=self._reset_idle_timer,
        )
        screensaver_timeout.grid(row=2, column=1, sticky="w", padx=6, pady=(0, 10))
        screensaver_timeout.bind("<Return>", self._reset_idle_timer)
        screensaver_timeout.bind("<FocusOut>", self._reset_idle_timer)
        tk.Label(
            panel,
            text="0 disables; each server gets its own QPS, lag, and catch-up snakes",
            font=(FONT, 8),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
        ).grid(row=2, column=2, columnspan=4, sticky="w", padx=6, pady=(0, 10))

    def _create_metric_group(
        self,
        parent: tk.Frame,
        title: str,
        detail: str,
        row: int,
        column: int,
    ) -> tuple[tk.Frame, tk.Label]:
        group = tk.Frame(parent, bg=PANEL, highlightbackground=YELLOW, highlightthickness=1)
        group.grid(
            row=row,
            column=column,
            sticky="nsew",
            padx=(0, 5) if column == 0 else (5, 5) if column == 1 else (5, 0),
            pady=4,
        )
        group.grid_columnconfigure(0, weight=1)
        tk.Label(
            group,
            text=title,
            font=(FONT, 9, "bold"),
            fg=CYAN,
            bg=PANEL,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 1))
        tk.Label(
            group,
            text=detail,
            font=(FONT, 7),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 5))
        rows = tk.Frame(group, bg=PANEL)
        rows.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 7))
        rows.grid_columnconfigure(0, weight=1)
        empty_label = tk.Label(
            rows,
            text="No server configured",
            font=(FONT, 8),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
        )
        empty_label.pack(fill="x")
        return rows, empty_label

    @staticmethod
    def _create_server_group(parent: tk.Frame, row: int, title: str) -> tk.Frame:
        group = tk.Frame(parent, bg=PANEL, highlightbackground=YELLOW, highlightthickness=1)
        group.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        tk.Label(
            group,
            text=title,
            font=(FONT, 9, "bold"),
            fg=CYAN,
            bg=PANEL,
            anchor="w",
            padx=10,
            pady=7,
        ).pack(fill="x")
        return group

    def _create_server_widgets(
        self, index: int, settings: MySQLConnectionSettings
    ) -> ServerMonitor:
        server_id = f"server-{index + 1}"
        server_label = settings.host or "LOCAL SOCKET"
        metric_values: dict[str, tk.Label] = {}
        status_row = tk.Frame(self.status_rows_frame, bg=PANEL)
        status_row.pack(fill="x", pady=2)
        status_row.grid_columnconfigure(0, weight=1)
        target_label = tk.Label(
            status_row,
            text=server_label,
            font=(FONT, 8, "bold"),
            fg=WHITE,
            bg=PANEL,
            anchor="w",
        )
        target_label.grid(row=0, column=0, sticky="ew", padx=(4, 10))
        status_area = tk.Frame(status_row, bg=PANEL)
        status_area.grid(row=0, column=1, sticky="e", padx=5)
        status_dot = tk.Canvas(
            status_area, width=12, height=12, bg=PANEL, highlightthickness=0
        )
        status_dot.pack(side="left", padx=(0, 5), pady=2)
        status_light = status_dot.create_oval(2, 2, 10, 10, fill=MUTED, outline="")
        status_label = tk.Label(
            status_area,
            text="CONNECTING",
            font=(FONT, 8, "bold"),
            fg=WHITE,
            bg=PANEL,
        )
        status_label.pack(side="left")
        status_message = tk.Label(
            status_row,
            text="Waiting for first sample...",
            font=(FONT, 8),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
            justify="left",
        )
        status_message.grid(row=0, column=2, sticky="ew", padx=10)
        status_row.grid_columnconfigure(2, weight=2)

        for key, rows in self.metric_rows.items():
            self.metric_empty_labels[key].pack_forget()
            metric_row = tk.Frame(rows, bg=PANEL)
            metric_row.pack(fill="x", pady=1)
            metric_row.grid_columnconfigure(0, weight=1)
            tk.Label(
                metric_row,
                text=server_label,
                font=(FONT, 8),
                fg=WHITE,
                bg=PANEL,
                anchor="w",
            ).grid(row=0, column=0, sticky="ew")
            value = tk.Label(
                metric_row,
                text="--",
                font=(FONT, 11, "bold"),
                fg=CYAN,
                bg=PANEL,
                anchor="e",
            )
            value.grid(row=0, column=1, sticky="e", padx=(8, 0))
            metric_values[key] = value

        transaction_row = tk.Frame(
            self.transaction_rows_frame,
            bg=PANEL,
            highlightbackground=EDGE,
            highlightthickness=1,
            padx=8,
            pady=6,
        )
        transaction_row.pack(fill="x", pady=3)
        transaction_row.grid_columnconfigure(0, weight=1)
        transaction_header = tk.Frame(transaction_row, bg=PANEL)
        transaction_header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        transaction_header.grid_columnconfigure(0, weight=1)
        tk.Label(
            transaction_header,
            text=server_label,
            font=(FONT, 8, "bold"),
            fg=WHITE,
            bg=PANEL,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew")
        transaction_user_label = tk.Label(
            transaction_header,
            text="USER: --",
            font=(FONT, 8, "bold"),
            fg=WHITE,
            bg=PANEL,
            anchor="e",
        )
        transaction_user_label.grid(row=0, column=1, sticky="e", padx=(8, 14))
        transaction_time_label = tk.Label(
            transaction_header,
            text="AGE: --",
            font=(FONT, 8, "bold"),
            fg=WHITE,
            bg=PANEL,
            anchor="e",
        )
        transaction_time_label.grid(row=0, column=2, sticky="e")
        sql_frame = tk.Frame(transaction_row, bg=PANEL)
        sql_frame.grid(row=1, column=0, columnspan=2, sticky="ew")
        sql_frame.grid_columnconfigure(0, weight=1)
        transaction_sql = tk.Text(
            sql_frame,
            height=2,
            wrap="word",
            font=(FONT, 8),
            fg=WHITE,
            bg=BACKGROUND,
            insertbackground=CYAN,
            relief="flat",
            highlightbackground=EDGE,
            highlightcolor=CYAN,
            highlightthickness=1,
        )
        transaction_sql.grid(row=0, column=0, sticky="ew")
        scrollbar = tk.Scrollbar(sql_frame, orient="vertical", command=transaction_sql.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        transaction_sql.configure(yscrollcommand=scrollbar.set, state="disabled")
        self._set_transaction_sql(transaction_sql, "No active InnoDB transaction")

        return ServerMonitor(
            server_id=server_id,
            settings=settings,
            status_row=status_row,
            target_label=target_label,
            status_dot=status_dot,
            status_light=status_light,
            status_label=status_label,
            metric_values=metric_values,
            transaction_user_label=transaction_user_label,
            transaction_time_label=transaction_time_label,
            transaction_sql=transaction_sql,
            message_label=status_message,
        )

    def _connect_servers(self) -> None:
        try:
            port = int(self.port_var.get())
        except ValueError:
            self._show_form_error("Port must be a number between 1 and 65535.")
            return
        if not 1 <= port <= 65535:
            self._show_form_error("Port must be between 1 and 65535.")
            return
        user = self.user_var.get().strip()
        if not user:
            self._show_form_error("MySQL username cannot be empty.")
            return

        settings_list = build_server_settings(
            self.host1_var.get(),
            self.host2_var.get(),
            port=port,
            user=user,
            password=self.password_var.get(),
            socket_path=get_socket_path(),
            use_ssl=self.ssl_var.get(),
            ssl_ca=os.environ.get("MYSQL_SSL_CA"),
        )

        for server in self.servers:
            if server.poll_after_id is not None:
                try:
                    self.root.after_cancel(server.poll_after_id)
                except tk.TclError:
                    pass
        for key, rows in self.metric_rows.items():
            for child in rows.winfo_children():
                if child is not self.metric_empty_labels[key]:
                    child.destroy()
            self.metric_empty_labels[key].pack(fill="x")
        for row in self.status_rows_frame.winfo_children():
            row.destroy()
        for row in self.transaction_rows_frame.winfo_children():
            row.destroy()
        self.servers = []
        for index, settings in enumerate(settings_list):
            server = self._create_server_widgets(index, settings)
            self.servers.append(server)

        self.form_message_label.configure(
            text=f"Monitoring {len(self.servers)} server(s). Each server refreshes independently.",
            fg=MUTED,
        )
        self._refresh_screensaver_servers()
        for server in self.servers:
            self._schedule_poll(server, 0)

    def _schedule_poll(self, server: ServerMonitor, delay_ms: int) -> None:
        if self.closed or server not in self.servers:
            return
        if server.poll_after_id is not None:
            try:
                self.root.after_cancel(server.poll_after_id)
            except tk.TclError:
                pass
        server.poll_after_id = self.root.after(
            delay_ms, lambda current=server: self._start_server_poll(current)
        )

    def _start_server_poll(self, server: ServerMonitor) -> None:
        server.poll_after_id = None
        if self.closed or server not in self.servers or server.poll_in_flight:
            return
        server.poll_in_flight = True
        worker = threading.Thread(
            target=self._fetch_metrics,
            args=(server,),
            daemon=True,
        )
        server.worker = worker
        self.workers.add(worker)
        worker.start()

    def _fetch_metrics(self, server: ServerMonitor) -> None:
        try:
            self.results.put((server, read_metrics(server.settings), None))
        except (MetricsError, ImportError) as error:
            self.results.put((server, None, str(error)))

    def _check_results(self) -> None:
        if self.closed:
            return
        while True:
            try:
                server, snapshot, error = self.results.get_nowait()
            except queue.Empty:
                break
            if server not in self.servers:
                continue
            server.poll_in_flight = False
            if error is not None:
                self._show_server_error(server, error)
            elif snapshot is not None:
                self._show_server_metrics(server, snapshot)
            self._schedule_poll(server, 1000)
        self.workers = {worker for worker in self.workers if worker.is_alive()}
        self.root.after(100, self._check_results)

    def _show_server_metrics(
        self, server: ServerMonitor, snapshot: MetricSnapshot
    ) -> None:
        qps = server.rate.update(snapshot.queries, snapshot.sampled_at)
        server.current_qps = qps
        lag = snapshot.replication_lag_seconds
        eta = server.catchup_estimator.update(lag, snapshot.sampled_at)
        server.current_replication_lag = lag
        server.current_catchup_seconds = eta
        self._refresh_screensaver_server(server)

        values = server.metric_values
        values["uptime"].configure(text=format_duration(snapshot.uptime_seconds))
        values["connections"].configure(text=f"{snapshot.connections:,}")
        values["qps"].configure(text="--" if qps is None else f"{qps:,.1f}")
        values["dirty_pages"].configure(text=f"{snapshot.dirty_pages:,}")
        values["replication_lag"].configure(
            text="N/A" if lag is None else format_duration(lag)
        )
        if lag is None:
            catchup_text = "N/A"
        elif eta is None:
            catchup_text = "--"
        else:
            catchup_text = format_duration(math.ceil(eta))
        values["catchup"].configure(text=catchup_text)

        if snapshot.transaction_error:
            server.transaction_user_label.configure(text="USER: unavailable")
            server.transaction_time_label.configure(text="AGE: --")
            self._set_transaction_sql(
                server.transaction_sql,
                f"Unable to read transaction details: {snapshot.transaction_error}",
            )
        elif snapshot.transaction_user is None:
            server.transaction_user_label.configure(text="USER: --")
            server.transaction_time_label.configure(text="AGE: --")
            self._set_transaction_sql(
                server.transaction_sql, "No active InnoDB transaction"
            )
        else:
            duration = snapshot.transaction_time_seconds or 0
            server.transaction_user_label.configure(
                text=f"USER: {snapshot.transaction_user}"
            )
            server.transaction_time_label.configure(
                text=f"AGE: {format_duration(duration)}"
            )
            self._set_transaction_sql(
                server.transaction_sql,
                snapshot.transaction_sql or "No active SQL statement (transaction is idle).",
            )

        warnings = []
        if snapshot.replication_error:
            warnings.append(f"Replication unavailable: {snapshot.replication_error}")
        if snapshot.transaction_error:
            warnings.append(f"Transaction details unavailable: {snapshot.transaction_error}")
        sampled = datetime.now().strftime("%H:%M:%S")
        message = f"Updated {sampled}"
        color = MUTED
        if warnings:
            message += "  " + "  ".join(warnings)
            color = ERROR
        server.message_label.configure(text=message, fg=color)
        self._set_server_status(server, "CONNECTED", CONNECTED)

    def _show_server_error(self, server: ServerMonitor, error: str) -> None:
        server.rate.reset()
        server.catchup_estimator.reset()
        server.current_qps = None
        server.current_replication_lag = None
        server.current_catchup_seconds = None
        self._refresh_screensaver_server(server)
        for value in server.metric_values.values():
            value.configure(text="--")
        server.transaction_user_label.configure(text="USER: --")
        server.transaction_time_label.configure(text="AGE: --")
        self._set_transaction_sql(server.transaction_sql, "Connection unavailable.")
        server.message_label.configure(text=f"Unable to read metrics: {error}", fg=ERROR)
        self._set_server_status(server, "DISCONNECTED", ERROR)

    def _show_form_error(self, error: str) -> None:
        self.form_message_label.configure(text=error, fg=ERROR)

    def _set_server_status(self, server: ServerMonitor, text: str, color: str) -> None:
        server.status_dot.itemconfigure(server.status_light, fill=color)
        server.status_label.configure(text=text, fg=color)

    @staticmethod
    def _set_transaction_sql(widget: tk.Text, query: str) -> None:
        if widget.get("1.0", "end-1c") == query:
            return
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", query)
        widget.configure(state="disabled")

    def _handle_user_activity(self, event: tk.Event) -> str | None:
        if self.screensaver is not None:
            if (
                event.type == tk.EventType.Motion
                and time.monotonic() - self.screensaver_started_at < 0.4
            ):
                return "break"
            self._dismiss_screensaver()
            return "break"
        self._reset_idle_timer()
        return None

    def _reset_idle_timer(self, _event: tk.Event | None = None) -> None:
        if self.idle_after_id is not None:
            try:
                self.root.after_cancel(self.idle_after_id)
            except tk.TclError:
                pass
            self.idle_after_id = None
        if self.closed or self.screensaver is not None:
            return

        try:
            timeout_seconds = int(self.screensaver_timeout_var.get())
        except ValueError:
            self.form_message_label.configure(
                text="Screensaver timeout must be a whole number from 0 to 3600 seconds.",
                fg=ERROR,
            )
            return
        if not 0 <= timeout_seconds <= 3600:
            self.form_message_label.configure(
                text="Screensaver timeout must be between 0 and 3600 seconds.",
                fg=ERROR,
            )
            return
        if timeout_seconds == 0:
            return
        self.idle_after_id = self.root.after(
            timeout_seconds * 1000, self._enter_screensaver
        )

    def _enter_screensaver(self) -> None:
        self.idle_after_id = None
        if self.closed or not self.servers:
            return
        self.screensaver_started_at = time.monotonic()
        first = self.servers[0]
        self.screensaver = NetWareScreensaver(
            self.root,
            first.settings.target,
            first.current_qps,
            self._dismiss_screensaver,
        )
        self._refresh_screensaver_servers()

    def _refresh_screensaver_servers(self) -> None:
        for server in self.servers:
            self._refresh_screensaver_server(server)

    def _refresh_screensaver_server(self, server: ServerMonitor) -> None:
        if self.screensaver is None:
            return
        self.screensaver.set_server_metrics(
            server.server_id,
            server.settings.target,
            server.current_qps,
            server.current_replication_lag,
            server.current_catchup_seconds,
        )

    def _dismiss_screensaver(self) -> None:
        if self.screensaver is None:
            return
        screensaver = self.screensaver
        self.screensaver = None
        screensaver.close()
        self._reset_idle_timer()

    def _close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.idle_after_id is not None:
            try:
                self.root.after_cancel(self.idle_after_id)
            except tk.TclError:
                pass
            self.idle_after_id = None
        for server in self.servers:
            if server.poll_after_id is not None:
                try:
                    self.root.after_cancel(server.poll_after_id)
                except tk.TclError:
                    pass
                server.poll_after_id = None
        if self.screensaver is not None:
            screensaver = self.screensaver
            self.screensaver = None
            screensaver.close()
        self.form_message_label.configure(
            text="Waiting for outstanding MySQL requests to finish...", fg=YELLOW
        )
        self.connect_button.configure(state="disabled")
        self._finish_close()

    def _finish_close(self) -> None:
        self.workers = {worker for worker in self.workers if worker.is_alive()}
        if self.workers:
            self.root.after(50, self._finish_close)
            return
        self.root.destroy()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Monitor MySQL server metrics.")
    parser.add_argument(
        "--host",
        "--host-1",
        dest="host1",
        help="hostname or IP for Host 1 (overrides MYSQL_HOST)",
    )
    parser.add_argument(
        "--host-2",
        dest="host2",
        help="hostname or IP for Host 2 (overrides MYSQL_HOST_2)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    root = tk.Tk()
    MysqlMonitor(root, host1=args.host1, host2=args.host2)
    root.mainloop()


if __name__ == "__main__":
    main()
