"""Regression tests for the MQTT test endpoint."""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


SOURCE = (
    Path(__file__).resolve().parents[1]
    / "pm_dashboard"
    / "pm_dashboard.py"
)


def load_endpoint(args):
    """Load the actual endpoint without starting hardware services."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))

    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "test_mqtt"
    )

    # Isolate endpoint logic from Flask route registration.
    function.decorator_list = []

    module = ast.parse("")
    module.body = [function]
    ast.fix_missing_locations(module)

    mqtt = Mock(return_value=(True, None))

    namespace = {
        "request": SimpleNamespace(args=args),
        "_test_mqtt": mqtt,
    }

    exec(
        compile(module, str(SOURCE), "exec"),
        namespace,
    )

    return namespace["test_mqtt"], mqtt


class MQTTTestPortParsingTests(unittest.TestCase):

    def check_connection(self, host, port):
        endpoint, mqtt = load_endpoint({
            "host": host,
            "port": str(port),
            "username": "test-user",
            "password": "test-password",
        })

        result = endpoint()

        mqtt.assert_called_once_with({
            "host": host,
            "port": port,
            "username": "test-user",
            "password": "test-password",
        })

        self.assertEqual(result, {
            "status": True,
            "data": {
                "status": True,
                "error": None,
            },
        })

    def test_localhost(self):
        self.check_connection("localhost", 1883)

    def test_ipv4_address(self):
        self.check_connection("192.0.2.10", 1883)

    def test_hostname(self):
        self.check_connection("mqtt.example.com", 1883)

    def test_custom_port(self):
        self.check_connection("localhost", 2883)

    def test_ipv6_address(self):
        self.check_connection("::1", 1883)

    def test_missing_port(self):
        endpoint, mqtt = load_endpoint({
            "host": "localhost",
            "username": "",
            "password": "",
        })

        self.assertEqual(endpoint(), {
            "status": False,
            "error": "[ERROR] port not found",
        })

        mqtt.assert_not_called()


if __name__ == "__main__":
    unittest.main()
