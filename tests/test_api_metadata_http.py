"""HTTP contract tests for API metadata."""

import ast
import sys
import unittest

from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from flask import Flask
from flask_cors import cross_origin


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "pm_dashboard" / "pm_dashboard.py"
VERSION = ROOT / "pm_dashboard" / "version.py"


def create_test_app(device_info):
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

    module = ast.parse("")
    module.body = functions
    ast.fix_missing_locations(module)

    version_data = {}
    exec(VERSION.read_text(), version_data)

    package = ModuleType("pm_dashboard")
    package.__path__ = []

    version = ModuleType("pm_dashboard.version")
    version.__version__ = version_data["__version__"]

    app = Flask(__name__)
    app.testing = True

    namespace = {
        "__name__": "pm_dashboard.pm_dashboard",
        "__package__": "pm_dashboard",
        "__app__": app,
        "__api_prefix__": "/api/v1.0",
        "__device_info__": device_info,
        "cross_origin": cross_origin,
    }

    exec(
        compile(module, str(SOURCE), "exec"),
        namespace,
    )

    return app, package, version


class APIMetadataHTTPTests(unittest.TestCase):

    def setUp(self):
        self.device = {
            "id": "pironman5",
            "version": "1.2.3",
            "peripherals": ["oled", "ws2812"],
            "config_path": "/private/config",
        }

        self.app, package, version = create_test_app(
            self.device
        )

        self.dashboard_version = version.__version__

        modules = patch.dict(sys.modules, {
            "pm_dashboard": package,
            "pm_dashboard.version": version,
        })

        modules.start()
        self.addCleanup(modules.stop)

        self.client = self.app.test_client()
        self.url = "/api/v1.0/get-api-info"

    def test_http_status(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

    def test_content_type(self):
        response = self.client.get(self.url)
        self.assertTrue(response.is_json)

    def test_json_contract(self):
        response = self.client.get(self.url)

        self.assertEqual(response.get_json(), {
            "status": True,
            "data": {
                "api_version": "1.0",
                "dashboard_version": self.dashboard_version,
                "device_software_version": "1.2.3",
                "device_id": "pironman5",
                "schema_version": "1.0",
            },
        })

    def test_post_rejected(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 405)

    def test_put_rejected(self):
        response = self.client.put(self.url)
        self.assertEqual(response.status_code, 405)

    def test_delete_rejected(self):
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 405)

    def test_head_supported(self):
        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"")

    def test_sensitive_data_not_exposed(self):
        data = self.client.get(self.url).get_json()["data"]
        self.assertNotIn("config_path", data)
        self.assertNotIn("peripherals", data)

    def test_legacy_version(self):
        response = self.client.get(
            "/api/v1.0/get-version"
        )

        self.assertEqual(response.get_json(), {
            "status": True,
            "data": "1.2.3",
        })

    def test_legacy_device_info(self):
        response = self.client.get(
            "/api/v1.0/get-device-info"
        )

        self.assertEqual(response.get_json(), {
            "status": True,
            "data": self.device,
        })

    def test_legacy_connectivity(self):
        response = self.client.get(
            "/api/v1.0/test"
        )

        self.assertEqual(response.get_json(), {
            "status": True,
            "data": "OK",
        })


if __name__ == "__main__":
    unittest.main()
