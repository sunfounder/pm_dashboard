"""Isolated API metadata regression tests."""

import ast
import sys
import unittest

from pathlib import Path
from types import ModuleType
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "pm_dashboard" / "pm_dashboard.py"
VERSION = ROOT / "pm_dashboard" / "version.py"


def load_version():
    namespace = {}
    exec(
        compile(VERSION.read_text(), str(VERSION), "exec"),
        namespace,
    )
    return namespace["__version__"]


def load_endpoints(device_info, prefix="/api/v1.0"):
    tree = ast.parse(SOURCE.read_text())

    names = {
        "get_api_info",
        "get_version",
        "get_device_info",
        "test",
    }

    functions = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in names
    ]

    assert len(functions) == len(names)

    for function in functions:
        function.decorator_list = []

    module = ast.parse("")
    module.body = functions
    ast.fix_missing_locations(module)

    package = ModuleType("pm_dashboard")
    package.__path__ = []

    version = ModuleType("pm_dashboard.version")
    version.__version__ = load_version()

    namespace = {
        "__name__": "pm_dashboard.pm_dashboard",
        "__package__": "pm_dashboard",
        "__api_prefix__": prefix,
        "__device_info__": device_info,
    }

    exec(
        compile(module, str(SOURCE), "exec"),
        namespace,
    )

    def call(name):
        with patch.dict(sys.modules, {
            "pm_dashboard": package,
            "pm_dashboard.version": version,
        }):
            return namespace[name]()

    return call


class APIMetadataTests(unittest.TestCase):

    def test_metadata_contract(self):
        call = load_endpoints({
            "id": "pironman5",
            "version": "1.2.3",
        })

        self.assertEqual(call("get_api_info"), {
            "status": True,
            "data": {
                "api_version": "1.0",
                "dashboard_version": load_version(),
                "device_software_version": "1.2.3",
                "device_id": "pironman5",
                "schema_version": "1.0",
            },
        })

    def test_dynamic_api_version(self):
        call = load_endpoints({}, "/api/v2.0")
        self.assertEqual(
            call("get_api_info")["data"]["api_version"],
            "2.0",
        )

    def test_missing_device_metadata(self):
        call = load_endpoints({})
        data = call("get_api_info")["data"]

        self.assertIsNone(data["device_id"])
        self.assertIsNone(
            data["device_software_version"]
        )

    def test_uninitialized_device_metadata(self):
        call = load_endpoints(None)
        data = call("get_api_info")["data"]

        self.assertIsNone(data["device_id"])
        self.assertIsNone(
            data["device_software_version"]
        )

    def test_model_independence(self):
        for model in (
            "pironman5",
            "pironman5-max",
            "pironman5-pro-max",
            "future-device",
        ):
            with self.subTest(model=model):
                call = load_endpoints({"id": model})
                self.assertEqual(
                    call("get_api_info")["data"]["device_id"],
                    model,
                )

    def test_sensitive_metadata_not_exposed(self):
        call = load_endpoints({
            "id": "pironman5",
            "version": "1.2.3",
            "config_path": "/private/config",
            "password": "secret",
            "token": "secret",
        })

        data = call("get_api_info")["data"]

        self.assertEqual(set(data), {
            "api_version",
            "dashboard_version",
            "device_software_version",
            "device_id",
            "schema_version",
        })

    def test_legacy_version_unchanged(self):
        call = load_endpoints({"version": "1.2.3"})

        self.assertEqual(call("get_version"), {
            "status": True,
            "data": "1.2.3",
        })

    def test_legacy_device_info_unchanged(self):
        device = {
            "id": "pironman5",
            "version": "1.2.3",
            "peripherals": ["oled", "ws2812"],
        }

        call = load_endpoints(device)

        self.assertEqual(call("get_device_info"), {
            "status": True,
            "data": device,
        })

    def test_legacy_connectivity_unchanged(self):
        call = load_endpoints({})

        self.assertEqual(call("test"), {
            "status": True,
            "data": "OK",
        })


if __name__ == "__main__":
    unittest.main()
