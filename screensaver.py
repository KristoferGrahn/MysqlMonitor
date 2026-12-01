from __future__ import annotations

import math
import random
import tkinter as tk
import time
from collections.abc import Callable
from dataclasses import dataclass


METRIC_INDEX = {"qps": 0, "replication": 1, "catchup": 2}
SERVER_METRIC_COLORS = (
    {"qps": "#00ff00", "replication": "#00ffff", "catchup": "#ffff00"},
    {"qps": "#ff4040", "replication": "#4080ff", "catchup": "#ff40ff"},
)


@dataclass
class Snake:
    server_id: str
    metric_key: str
    color: str
    body: list[tuple[int, int]]
    direction: tuple[int, int]
    turns_remaining: int
    length: int
    interval_ms: int
    random: random.Random
    next_move_at: float
    segment_items: list[int]
    label_item: int
    metric_text: str


def server_metric_color(server_index: int, metric_key: str) -> str:
    return SERVER_METRIC_COLORS[server_index][metric_key]


def snake_parameters(metric_value: float | None) -> tuple[int, int]:
    value = metric_value or 0.0
    if not math.isfinite(value) or value < 0:
        value = 0.0

    activity = min(1.0, math.log10(value + 1.0) / 3.0)
    segments = 6 + round(activity * 30)
    interval_ms = 160 - round(activity * 125)
    return segments, interval_ms


class NetWareScreensaver:
    def __init__(
        self,
        root: tk.Tk,
        target: str,
        queries_per_second: float | None,
        on_close: Callable[[], None],
    ) -> None:
        self.window = tk.Toplevel(root)
        self.window.attributes("-fullscreen", True)
        self.window.configure(bg="#000000")
        self.canvas = tk.Canvas(
            self.window, bg="#000000", highlightthickness=0, cursor="none"
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.focus_set()

        self.target = target
        self.on_close = on_close
        self.closed = False
        self.after_id: str | None = None
        self.cell_size = 18
        self.columns = max(1, self.window.winfo_screenwidth() // self.cell_size)
        self.rows = max(1, self.window.winfo_screenheight() // self.cell_size)
        self.snakes: dict[tuple[str, str], Snake] = {}
        self.server_order: dict[str, int] = {}
        self.set_server_metrics("server-1", target, queries_per_second, None, None)
        self.window.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after_id = self.window.after(50, self._tick)

    def set_server_metrics(
        self,
        server_id: str,
        target: str,
        queries_per_second: float | None,
        replication_lag_seconds: int | None,
        catchup_seconds: float | None,
    ) -> None:
        if server_id not in self.server_order:
            self.server_order[server_id] = len(self.server_order)
        server_index = self.server_order[server_id]
        self._set_snake(
            server_id, "qps", target, queries_per_second, "QPS", server_index
        )
        self._set_snake(
            server_id,
            "replication",
            target,
            replication_lag_seconds,
            "REPLICATION LAG",
            server_index,
        )
        self._set_snake(
            server_id,
            "catchup",
            target,
            catchup_seconds,
            "CATCH-UP ETA",
            server_index,
        )

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.after_id is not None:
            try:
                self.window.after_cancel(self.after_id)
            except tk.TclError:
                pass
        try:
            self.window.destroy()
        except tk.TclError:
            pass

    def _set_snake(
        self,
        server_id: str,
        metric_key: str,
        target: str,
        metric_value: float | None,
        label: str,
        server_index: int,
    ) -> None:
        key = (server_id, metric_key)
        snake = self.snakes.get(key)
        if metric_value is None and metric_key != "qps":
            if snake is not None:
                for item in snake.segment_items:
                    self.canvas.itemconfigure(item, state="hidden")
                self.canvas.itemconfigure(snake.label_item, state="hidden")
                del self.snakes[key]
            return

        length, interval_ms = snake_parameters(metric_value)
        length = min(length, max(1, self.columns - 1))
        if metric_value is None:
            value_text = "--"
        elif metric_key == "qps":
            value_text = f"{metric_value:,.1f}/s"
        else:
            value_text = f"{metric_value:,.0f}s"
        metric_text = f"{target} | {label}: {value_text}"
        if snake is None:
            snake = self._create_snake(
                server_id,
                metric_key,
                target,
                server_index,
                length,
                interval_ms,
                metric_text,
            )
            self.snakes[key] = snake
        elif snake.color != server_metric_color(server_index, metric_key):
            snake.color = server_metric_color(server_index, metric_key)
            for item in snake.segment_items:
                self.canvas.itemconfigure(item, fill=snake.color)
            self.canvas.itemconfigure(snake.label_item, fill=snake.color)
        snake.length = length
        snake.interval_ms = interval_ms
        snake.metric_text = metric_text

    def _create_snake(
        self,
        server_id: str,
        metric_key: str,
        target: str,
        server_index: int,
        length: int,
        interval_ms: int,
        metric_text: str,
    ) -> Snake:
        lane = server_index * len(METRIC_INDEX) + METRIC_INDEX[metric_key]
        row = min(self.rows - 1, max(0, round(self.rows * (lane + 1) / 7)))
        head_column = min(self.columns - 1, max(length, self.columns // 2))
        body = [
            (head_column - offset, row)
            for offset in range(min(length, head_column + 1))
        ]
        label_item = self.canvas.create_text(
            0,
            0,
            anchor="nw",
            font=("TkFixedFont", 12, "bold"),
            fill=server_metric_color(server_index, metric_key),
            text=metric_text,
        )
        return Snake(
            server_id=server_id,
            metric_key=metric_key,
            color=server_metric_color(server_index, metric_key),
            body=body,
            direction=(1, 0),
            turns_remaining=random.Random(f"{target}:{metric_key}").randint(8, 24),
            length=length,
            interval_ms=interval_ms,
            random=random.Random(f"{target}:{metric_key}:turns"),
            next_move_at=time.monotonic() + interval_ms / 1000,
            segment_items=[],
            label_item=label_item,
            metric_text=metric_text,
        )

    def _tick(self) -> None:
        if self.closed:
            return

        now = time.monotonic()
        for snake in self.snakes.values():
            if now >= snake.next_move_at:
                self._move_snake(snake)
                snake.next_move_at = now + snake.interval_ms / 1000
            self._draw_snake(snake)
        self._draw_labels()
        interval_ms = min((snake.interval_ms for snake in self.snakes.values()), default=160)
        interval_ms = min(interval_ms, 25)
        self.after_id = self.window.after(interval_ms, self._tick)

    def _move_snake(self, snake: Snake) -> None:
        dx, dy = snake.direction
        next_head = (snake.body[0][0] + dx, snake.body[0][1] + dy)
        at_edge = not (
            0 <= next_head[0] < self.columns and 0 <= next_head[1] < self.rows
        )
        if at_edge or snake.turns_remaining <= 0:
            self._turn_snake(snake)
            dx, dy = snake.direction
            next_head = (snake.body[0][0] + dx, snake.body[0][1] + dy)
        else:
            snake.turns_remaining -= 1

        snake.body.insert(0, next_head)
        del snake.body[snake.length :]

    def _turn_snake(self, snake: Snake) -> None:
        head_x, head_y = snake.body[0]
        dx, dy = snake.direction
        turns = ((-dy, dx), (dy, -dx))
        valid_turns = [
            turn
            for turn in turns
            if 0 <= head_x + turn[0] < self.columns
            and 0 <= head_y + turn[1] < self.rows
        ]
        if not valid_turns:
            snake.direction = (-dx, -dy)
        else:
            snake.direction = snake.random.choice(valid_turns)
        snake.turns_remaining = snake.random.randint(8, 24)

    def _draw_snake(self, snake: Snake) -> None:
        while len(snake.segment_items) < len(snake.body):
            snake.segment_items.append(
                self.canvas.create_rectangle(
                    0, 0, 0, 0, fill=snake.color, outline=""
                )
            )
        for item, (column, row) in zip(snake.segment_items, snake.body):
            x1 = column * self.cell_size + 2
            y1 = row * self.cell_size + 2
            self.canvas.coords(
                item, x1, y1, x1 + self.cell_size - 4, y1 + self.cell_size - 4
            )
            self.canvas.itemconfigure(item, state="normal")
        for item in snake.segment_items[len(snake.body) :]:
            self.canvas.itemconfigure(item, state="hidden")

    def _draw_labels(self) -> None:
        slot_width = max(1, self.canvas.winfo_width() // 3)
        for (server_id, metric_key), snake in self.snakes.items():
            metric_index = METRIC_INDEX[metric_key]
            server_index = self.server_order[server_id]
            x = 12 + metric_index * slot_width
            y = 12 + server_index * 24
            self.canvas.coords(snake.label_item, x, y)
            self.canvas.itemconfigure(
                snake.label_item, text=snake.metric_text, state="normal"
            )
