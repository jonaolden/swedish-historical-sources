import importlib.util
import inspect
import sys
import tempfile
import typing
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build
from swedish_historical_sources import Tools as PackageTools

BUNDLE_PATH = ROOT / "dist" / "swedish_historical_sources.py"


def load_bundle():
    spec = importlib.util.spec_from_file_location(
        "swedish_historical_sources_bundle_test", BUNDLE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ModularBundleTests(unittest.TestCase):
    def test_bundle_is_up_to_date(self):
        self.assertEqual(
            BUNDLE_PATH.read_text(encoding="utf-8"),
            build.bundle(),
            "dist/swedish_historical_sources.py is stale; run python3 build.py",
        )

    def test_bundle_matches_package_public_api(self):
        module = load_bundle()
        self.assertTrue(hasattr(module, "Tools"))
        self.assertTrue(hasattr(module, "Valves"))
        package_tools = PackageTools()
        bundle_tools = module.Tools()
        package_public = sorted(
            name for name in dir(package_tools)
            if not name.startswith("_") and callable(getattr(package_tools, name))
        )
        bundle_public = sorted(
            name for name in dir(bundle_tools)
            if not name.startswith("_") and callable(getattr(bundle_tools, name))
        )
        self.assertEqual(package_public, bundle_public)
        self.assertEqual(len(bundle_public), 33)
        for new_method in (
            "ra_get_page_text", "export_citations", "search_all",
            "ksamsok_search", "isof_search", "riksdagen_search",
            "lexicon_lookup", "fetch_scan_image",
            "registers_search", "manuscripta_search",
            "alvin_get_record", "runeberg_search",
        ):
            self.assertIn(new_method, bundle_public)
        for name in bundle_public:
            fn = getattr(bundle_tools, name)
            self.assertTrue(
                inspect.iscoroutinefunction(fn),
                f"{name} must be async for Open WebUI",
            )
            self.assertEqual(
                str(inspect.signature(getattr(package_tools, name))),
                str(inspect.signature(fn)),
            )
            hints = typing.get_type_hints(fn)
            self.assertIn("return", hints, f"{name} type hints must resolve")

    def test_bundle_exposes_working_tools_instance(self):
        module = load_bundle()
        tools = module.Tools()
        with tempfile.TemporaryDirectory() as tmp:
            tools.valves.cache_dir = tmp
            idx = tools._cited_index()
            self.assertEqual(idx["entries"], 0)
            self.assertEqual(tools._lb_page_key("lb1", None, "5 (printed 3)"), "lb1|5")


if __name__ == "__main__":
    unittest.main()
