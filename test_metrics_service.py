import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import metrics_service as metrics


class MetricsTests(unittest.TestCase):
    def setUp(self):
        metrics._snapshot = None
        metrics._expires_at = 0
        self.end = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)
        self.start = self.end - timedelta(hours=24)
        self.rows = [
            dict(name="first", hour="2026-11-18T17:00:00Z", client_CountryOrRegion="US", client_Browser="Chrome",
                 request_count=100, error_count=4, duration_total=1000, duration_count=100),
            dict(name="second", hour="2026-11-18T17:00:00Z", client_CountryOrRegion="US", client_Browser="Firefox",
                 request_count=2, error_count=2, duration_total=200, duration_count=2),
            dict(name="first", hour="2026-11-18T18:00:00Z", client_CountryOrRegion="", client_Browser="",
                 request_count=3, error_count=1, duration_total=60, duration_count=3),
            dict(name="third", hour="2026-11-18T18:00:00Z", client_CountryOrRegion="CA", client_Browser="Chrome",
                 request_count=1, error_count=1, duration_total=20, duration_count=1),
            dict(name="fourth", hour="2026-11-18T18:00:00Z", client_CountryOrRegion="CA", client_Browser="Chrome",
                 request_count=1, error_count=1, duration_total=30, duration_count=1),
        ]

    def test_counts_include_all_requests_and_errors(self):
        snapshot = metrics.build_snapshot(self.rows, self.start, self.end)
        self.assertEqual(snapshot["total_calls"], 107)
        self.assertEqual(snapshot["total_errors"], 9)
        self.assertEqual(snapshot["error_rate"], "9/107 (8.41%)")
        self.assertEqual(sum(row["errors"] for row in snapshot["top_error_endpoints"]), 8)
        self.assertEqual(snapshot["hourly_calls"], [
            {"timestamp": "2026-11-18T17:00:00Z", "count": 102},
            {"timestamp": "2026-11-18T18:00:00Z", "count": 5},
        ])
        self.assertAlmostEqual(snapshot["avg_response_time_ms"], 1310 / 107)
        self.assertEqual(sum(row[2] for row in snapshot["traffic_rows"]), 107)

    def test_empty_window_is_valid(self):
        snapshot = metrics.build_snapshot([], self.start, self.end)
        self.assertEqual(snapshot["total_calls"], 0)
        self.assertEqual(snapshot["error_rate"], "0/0 (0.00%)")
        self.assertIsNone(snapshot["avg_response_time_ms"])

    def test_routes_share_one_snapshot_and_restrict_cors(self):
        client = metrics.app.test_client()
        with patch.object(metrics, "query_metrics", return_value=(self.rows, self.start, self.end)) as query:
            for path in ("/api/insights", "/api/error_rate", "/api/performance", "/api/traffic", "/health"):
                response = client.get(path, headers={"Origin": "http://192.168.1.17:5005"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Access-Control-Allow-Origin"], "http://192.168.1.17:5005")
            query.assert_called_once()
            self.assertNotIn("Access-Control-Allow-Origin", client.get("/health", headers={"Origin": "http://example.com"}).headers)

    def test_azure_failure_returns_unavailable_without_credentials(self):
        with patch.object(metrics, "query_metrics", side_effect=urllib.error.URLError("sensitive-upstream-details")):
            response = metrics.app.test_client().get("/api/insights")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("sensitive-upstream-details", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
