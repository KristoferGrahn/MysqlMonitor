import unittest

from mysqlmonitor import parse_args


class CommandLineTests(unittest.TestCase):
    def test_parses_one_or_two_hostnames(self) -> None:
        args = parse_args(
            ["--host", "db-one.example", "--host-2", "db-two.example"]
        )

        self.assertEqual(args.host1, "db-one.example")
        self.assertEqual(args.host2, "db-two.example")

    def test_supports_explicit_host_1_alias(self) -> None:
        args = parse_args(["--host-1", "db-one.example"])

        self.assertEqual(args.host1, "db-one.example")
        self.assertIsNone(args.host2)


if __name__ == "__main__":
    unittest.main()
