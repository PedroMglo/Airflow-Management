"""Equal-window metrics use bounded native API data, no workflow writes."""
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import workflow_metrics as metrics


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 14, 14, tzinfo=UTC)
        self.end = datetime(2026, 12, 14, 14, 15, tzinfo=UTC)

    def test_windows_require_equal_completed_nonoverlapping_intervals(self):
        values = metrics.windows("2026-12-14T13:00:00Z", "2026-12-14T13:15:00Z", 15, self.end)
        self.assertEqual(values[0][1], values[1][0])
        for before, after, length in [("2026-12-14T13:00:00Z", "2026-12-14T13:05:00Z", 15),
                                      ("2026-12-14T13:00:00Z", "2026-12-14T14:10:00Z", 15),
                                      ("bad", "2026-12-14T14:00:00Z", 15),
                                      ("2026-12-14T13:00:00Z", "2026-12-14T14:00:00Z", 1)]:
            with self.assertRaises(ValueError):
                metrics.windows(before, after, length, self.end)

    def test_paginated_inventory_and_exclusive_boundary(self):
        rows = [{"id": n, "created_at": "2026-12-14T14:00:00Z"} for n in range(100)]
        boundary = {"id": 100, "created_at": "2026-12-14T14:15:00Z"}
        def api(method, endpoint):
            self.assertEqual(method, "GET")
            return {"total_count": 101, "workflow_runs": rows if endpoint.endswith("page=1") else [boundary]}
        self.assertEqual(metrics.inventory("owner/manager", self.start, self.end, api), rows)
        with self.assertRaises(RuntimeError):
            metrics.inventory("owner/manager", self.start, self.end,
                              lambda *_: {"total_count": 101, "workflow_runs": rows})
        with self.assertRaises(ValueError):
            metrics.inventory("owner/manager", self.start, self.end,
                              lambda *_: {"total_count": 1000, "workflow_runs": []})

    def test_status_event_and_timing_are_distinct(self):
        run = {"workflow_id": 1, "event": "workflow_run", "status": "completed", "conclusion": "skipped",
               "created_at": "2026-12-14T14:00:00Z", "run_started_at": "2026-12-14T14:00:05Z",
               "updated_at": "2026-12-14T14:00:15Z"}
        row = metrics.summarize([run, run | {"event": "other", "status": "queued"}])[1]
        self.assertEqual(row["conclusions"], {"skipped": 1, "pending": 1})
        self.assertEqual(row["events"], {"workflow_run": 1, "other": 1})
        self.assertEqual(row["queue_median_seconds"], 5)
        self.assertEqual(row["wall_median_seconds"], 10)
        self.assertEqual(row["timed"], 1)
