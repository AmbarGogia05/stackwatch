#!/usr/bin/env python3
import contextlib
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

loader = importlib.machinery.SourceFileLoader("stackwatch", str(Path(__file__).resolve().parents[1] / "stackwatch"))
sw = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(sw)


def snapshot(*down):
    return {"clusters": {name: {"ok": name not in down, "last_ok": 100,
                                "error": "SSH failed" if name in down else ""}
                         for name in ("a", "b", "c", "d", "local", "disabled")},
            "claude": {}}


class Notifications(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.ini"
            path.write_text("[general]\nnotify_unreachable = true\nnotify_macos = false\n"
                            "ntfy_topic = private-topic\n")
            self.cfg = sw.Config(path)
            self.assertTrue(self.cfg.notify_outage)
        self.cfg.clusters = [sw.Cluster(name, name) for name in ("a", "b", "c", "d", "local")]
        self.cfg.clusters.append(sw.Cluster("disabled", "disabled", enabled=False))
        self.urlopen = self.enter_patch(sw.urllib.request, "urlopen")
        self.connected = self.enter_patch(sw, "hub_connected", return_value=True)

    def enter_patch(self, obj, name, **kwargs):
        mock = patch.object(obj, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def test_mixed_batch_and_single_event_compatibility(self):
        fail = {"kind": "fail", "title": "❌ Job failed", "body": "exit 1"}
        done = {"kind": "done", "title": "Job completed", "body": ""}
        sw.notify(self.cfg, [done, fail])
        self.urlopen.assert_called_once()
        req = self.urlopen.call_args.args[0]
        self.assertEqual(req.get_header("Title"), "stackwatch: 2 events")
        self.assertEqual(req.get_header("Priority"), "high")
        self.assertEqual(req.get_header("Tags"), "white_check_mark,x")
        self.assertEqual(req.data.decode(), "Job completed\n\n❌ Job failed\nexit 1")
        self.urlopen.reset_mock()
        sw.notify(self.cfg, [fail])
        self.urlopen.assert_called_once()
        req = self.urlopen.call_args.args[0]
        self.assertEqual(req.get_header("Title"), " Job failed")
        self.assertEqual(req.get_header("Tags"), "x")
        self.assertEqual(req.get_header("Priority"), "high")
        self.assertEqual(req.data, b"exit 1")

    def test_half_down_partial_recovery_and_json_round_trip(self):
        old, down, partial, recovered = snapshot(), snapshot("a", "b"), snapshot("b"), snapshot()
        with patch.object(sw, "now", return_value=100):
            self.assertEqual(sw.diff_events(self.cfg, old, down), [])
        down = json.loads(json.dumps(down))
        with patch.object(sw, "now", return_value=160):
            self.assertEqual(sw.diff_events(self.cfg, down, partial), [])
        with patch.object(sw, "now", return_value=220):
            events = sw.diff_events(self.cfg, partial, recovered)
        self.assertEqual(len(events), 1)
        start, end = (sw.dt.datetime.fromtimestamp(ts).strftime("%H:%M") for ts in (100, 220))
        self.assertEqual(events[0]["title"], f"hub lost network: 2 servers unreachable {start}-{end}")
        self.assertNotIn("network_outage", recovered)
        sw.notify(self.cfg, events)
        self.urlopen.assert_called_once()
        self.assertEqual(sw.diff_events(self.cfg, recovered, snapshot()), [])
        self.connected.assert_not_called()

    def test_all_down_with_one_enabled_remote(self):
        self.cfg.clusters = [sw.Cluster("a", "a"), sw.Cluster("local", "local"),
                             sw.Cluster("b", "b", enabled=False)]
        down = snapshot("a")
        self.assertEqual(sw.diff_events(self.cfg, snapshot(), down), [])
        self.assertEqual(down["network_outage"]["servers"], ["a"])
        self.connected.assert_not_called()

    def test_probe_distinguishes_isolated_failure_from_hub_outage(self):
        down = snapshot("a")
        events = sw.diff_events(self.cfg, snapshot(), down)
        self.assertEqual([e["title"] for e in events], ["a unreachable"])
        self.assertNotIn("network_outage", down)
        self.connected.return_value = False
        self.assertEqual(sw.diff_events(self.cfg, snapshot(), down), [])
        recovered = snapshot()
        self.assertEqual(sw.diff_events(self.cfg, down, recovered), [])
        self.assertIn("network_outage", recovered)
        self.connected.return_value = True
        self.assertEqual([e["kind"] for e in sw.diff_events(self.cfg, recovered, snapshot())], ["outage"])

    def test_outage_toggle_only_controls_summary(self):
        events = [{"kind": "outage", "title": "summary"}, {"kind": "net", "title": "a unreachable"}]
        self.cfg.notify_unreachable = False
        sw.notify(self.cfg, events)
        self.urlopen.assert_not_called()
        self.cfg.notify_unreachable = True
        self.cfg.notify_outage = False
        sw.notify(self.cfg, events)
        self.urlopen.assert_called_once()
        self.assertEqual(self.urlopen.call_args.args[0].data, b"a unreachable")

    def test_errors_log_status_without_topic(self):
        url = self.cfg.ntfy_server + "/" + self.cfg.ntfy_topic
        for error, status in ((urllib.error.HTTPError(url, 429, url, {}, None), "HTTP 429"),
                              (urllib.error.URLError(url), "no HTTP status")):
            with self.subTest(status=status), contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.urlopen.side_effect = error
                sw.notify(self.cfg, [{"kind": "done", "title": "Done"}])
                self.assertIn(status, stderr.getvalue())
                self.assertNotIn(self.cfg.ntfy_topic, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
