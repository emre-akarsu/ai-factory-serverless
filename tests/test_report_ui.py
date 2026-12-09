import json
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.report_ui import render_site


def sample(slug="scoped-memory"):
    return {
        "slug": slug, "title": "Scoped memory", "group": "Knowledge & memory",
        "method": "Retrieve within a subject scope.",
        "limitations": "Uses synthetic, local records.",
        "implementation": "factory/store.py", "provenance": "Fixture",
        "cases": [
            {"name": "Remember", "input": {"region": "Dublin"}, "expected": "Dublin",
             "actual": "Dublin", "passed": True, "baseline": {"actual": None, "passed": False}},
            {"name": "Missing scope", "input": {}, "expected": None,
             "actual": "Dublin", "passed": False},
            {"name": "Descriptive observation", "input": "timing", "expected": None,
             "actual": 4.2, "passed": None},
        ],
        "metrics": [{"label": "Warm delay", "value": 4.2, "unit": "ms"}],
        "evidence_url": "../results/scoped.json",
    }


class Tags(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.tags = []
        self.feed(data)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class ReportUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.meta = {"run_id": "unit", "generated_at": "2026-12-09T22:00:00+00:00"}

    def render(self, reports):
        render_site(self.root, reports, self.meta)
        return (self.root / "index.html").read_text()

    def test_dashboard_and_detail_reconcile_scored_denominators(self):
        index = self.render([sample()])
        self.assertIn("50%", index)
        self.assertIn("Has failures", index)
        detail = (self.root / "scoped-memory.html").read_text()
        tags = Tags(detail).tags
        self.assertEqual({a["data-status"] for t, a in tags if "data-case-link" in a},
                         {"pass", "fail", "unknown"})
        self.assertEqual(len([1 for t, a in tags if t == "details"]), 3)
        self.assertIn("0 / 1", detail)
        self.assertIn("1 / 1", detail)
        self.assertIn("1 gained a pass", detail)
        self.assertIn("Warm delay", detail)
        self.assertIn("Dublin", detail)
        self.assertIn('href="../results/scoped.json"', detail)
        for name in ("bench.css", "bench.js"):
            self.assertTrue((self.root / "assets" / name).is_file())

    def test_escaped_payloads_and_untrusted_external_url(self):
        report = sample()
        probe = '<script>alert("injected")</script>'
        report["title"] = report["cases"][0]["name"] = probe
        report["cases"][0]["input"] = {"query": probe}
        report["evidence_url"] = "javascript:alert(1)"
        self.render([report])
        detail = (self.root / "scoped-memory.html").read_text()
        self.assertNotIn(probe, detail)
        self.assertNotIn("javascript:", detail)
        scripts = [a.get("src") for t, a in Tags(detail).tags if t == "script"]
        self.assertEqual(scripts, ["assets/bench.js"])

    def test_safe_and_unique_output_names(self):
        for reports in ([sample("../escape")], [sample("index")], [sample(), sample()]):
            with self.subTest(slugs=[r["slug"] for r in reports]):
                with self.assertRaises(ValueError):
                    self.render(reports)
        self.assertFalse((self.root / "index.html").exists())

    def test_empty_and_unscored_are_not_passes(self):
        r = sample()
        r["cases"] = []
        empty = self.render([r])
        self.assertIn("Unscored", empty)
        self.assertNotIn("100%", empty)
        r["cases"] = [sample()["cases"][-1]]
        unknown = self.render([r])
        self.assertIn('data-unscored="1"', unknown)
        self.assertNotIn("100% Passed", unknown)
        r["cases"][0]["passed"] = "False"
        with self.assertRaises(ValueError):
            self.render([r])

    def test_large_nested_details_are_preserved(self):
        r = sample()
        r["cases"][0]["actual"] = {"list": list(range(20)), "nested": {"last": "full detail"}}
        self.render([r])
        self.assertIn("full detail", (self.root / "scoped-memory.html").read_text())
