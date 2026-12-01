import unittest

from screensaver import server_metric_color, snake_parameters


class ScreensaverMetricsTests(unittest.TestCase):
    def test_more_queries_make_the_snake_longer_and_faster(self) -> None:
        idle_length, idle_interval = snake_parameters(0)
        busy_length, busy_interval = snake_parameters(1000)

        self.assertGreater(busy_length, idle_length)
        self.assertLess(busy_interval, idle_interval)

    def test_snake_parameters_are_bounded_and_handle_invalid_rates(self) -> None:
        self.assertEqual(snake_parameters(None), snake_parameters(0))
        self.assertEqual(snake_parameters(float("nan")), snake_parameters(0))
        self.assertEqual(snake_parameters(float("inf")), snake_parameters(0))
        self.assertEqual(snake_parameters(1e12), snake_parameters(1000))

    def test_each_server_metric_pair_has_a_stable_distinct_color(self) -> None:
        metrics = ("qps", "replication", "catchup")
        colors = [
            server_metric_color(server_index, metric)
            for server_index in range(2)
            for metric in metrics
        ]

        self.assertEqual(
            colors,
            [
                server_metric_color(server_index, metric)
                for server_index in range(2)
                for metric in metrics
            ],
        )
        self.assertEqual(len(set(colors)), 2 * len(metrics))
        for color in colors:
            self.assertRegex(color, r"^#[0-9a-f]{6}$")


if __name__ == "__main__":
    unittest.main()
