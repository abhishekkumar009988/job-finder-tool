"""Offline regression tests. Run with python -m unittest discover -s tests."""
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import agents
import jobfeed


class QuotaTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state.json"
        self.mock(jobfeed, "STATE", self.state)
        self.mock(jobfeed, "DAILY_CAP", 48)  # Two posts per hour.
        self.mock(jobfeed, "DO_RESUME", False)
        self.mock(agents, "QUEUE", self.state.parent)
        self.mock(sys, "argv", ["agents.py", "20"])
        self.clock = self.mock(agents, "datetime")
        self.clock.now.return_value = datetime(2026, 6, 1, 14, 30)
        self.run_agents = self.mock(agents, "run_agents", return_value=[])
        self.collect = self.mock(agents, "collect", return_value=([], {}))
        self.send = self.mock(jobfeed, "tg_send", return_value=True)
        self.mock(jobfeed, "fmt", return_value="Example job")
        self.mock(jobfeed, "log")
        self.mock(agents.time, "sleep")

    def mock(self, obj, key, *args, **kwargs):
        p = patch.object(obj, key, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def seed(self, **overrides):
        data = dict(day="2026-06-01", hour_key="2026-06-01-14", hour_sent=2,
                    sent_today=12, seen=["previous"], count=50)
        data.update(overrides)
        jobfeed.save_json(self.state, data)
        return data

    def read(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def test_full_hour_preserves_state_and_skips_work_on_repeated_runs(self):
        before = self.seed()
        agents.main()
        agents.main()
        self.assertEqual(self.read(), before)
        self.run_agents.assert_not_called()
        self.collect.assert_not_called()
        self.send.assert_not_called()

    def test_next_hour_resets_hourly_quota_only(self):
        self.seed(hour_key="2026-06-01-13")
        agents.main()
        self.run_agents.assert_called_once()
        data = self.read()
        self.assertEqual(data["hour_key"], "2026-06-01-14")
        self.assertEqual((data["hour_sent"], data["sent_today"]), (0, 12))

    def test_daily_cap_stops_work(self):
        before = self.seed(sent_today=48, hour_sent=0)
        agents.main()
        self.run_agents.assert_not_called()
        self.send.assert_not_called()
        self.assertEqual(self.read(), before)

    def test_new_day_resets_both_counters(self):
        self.seed(day="2026-05-31", hour_key="2026-05-31-23", sent_today=48)
        agents.main()
        data = self.read()
        self.assertEqual((data["day"], data["hour_sent"], data["sent_today"]),
                         ("2026-06-01", 0, 0))
        self.assertEqual(data["count"], 50)

    def test_last_slot_is_counted_once(self):
        self.seed(hour_sent=1)
        self.collect.return_value = ([{"url": "https://example.org/job", "title": "Example"}], {})
        agents.main()
        agents.main()
        self.send.assert_called_once()
        data = self.read()
        self.assertEqual((data["hour_sent"], data["sent_today"]), (2, 13))
        self.assertEqual(data["count"], 51)

    def test_failed_delivery_consumes_no_quota(self):
        self.seed(hour_sent=1)
        self.collect.return_value = ([{"url": "https://example.org/job", "title": "Example"}], {})
        self.send.return_value = False
        agents.main()
        self.send.assert_called_once()
        data = self.read()
        self.assertEqual((data["hour_sent"], data["sent_today"]), (1, 12))
        self.assertEqual(data["seen"], ["previous"])
