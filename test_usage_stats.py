import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import app as dashboard_app


class UsageStatsSnapshotTests(unittest.TestCase):
    def test_folder_worker_recovery_preserves_work_freshness_and_transfer_errors(self):
        state = {"last_success_utc": "2026-12-14T10:00:00Z"}
        update = dashboard_app.update_folder_monitor_state
        with (
            patch.object(dashboard_app, "fetch_text_status_safely", return_value="pong"),
            patch.object(dashboard_app, "fetch_json", return_value={"status": "ok"}),
            patch.object(dashboard_app, "WORK_STATUS_STALE_MINUTES", 120),
        ):
            update(state, "worker_health_failed", {}, "2026-12-14T11:00:00Z")
            snapshot = dashboard_app.build_folder_monitor_observability(state, "2026-12-14T11:01:00Z")
            self.assertEqual(snapshot["work_status"], "error")
            update(state, "worker_health_ok", {}, "2026-12-14T11:02:00Z")
            snapshot = dashboard_app.build_folder_monitor_observability(state, "2026-12-14T13:00:00Z")
            self.assertEqual(snapshot["work_status"], "warning")
            self.assertEqual(snapshot["last_error_utc"], "2026-12-14T11:00:00Z")
            update(state, "failed", {}, "2026-12-14T13:01:00Z")
            update(state, "worker_health_ok", {}, "2026-12-14T13:02:00Z")
            self.assertEqual(dashboard_app.build_folder_monitor_observability(state, "2026-12-14T13:03:00Z")["work_status"], "error")

    def test_build_usage_snapshot_payload_groups_dimensions(self):
        payload = dashboard_app.build_usage_snapshot_payload(
            [
                {
                    "dimension": "api_name",
                    "name": "Freight Forecast",
                    "call_count": 12,
                    "window_start": "2026-05-27T00:00:00Z",
                    "window_end": "2026-06-26T00:00:00Z",
                    "refreshed_at": "2026-06-26T06:05:00Z",
                },
                {
                    "dimension": "product_id",
                    "name": "internal",
                    "call_count": 7,
                    "window_start": "2026-05-27T00:00:00Z",
                    "window_end": "2026-06-26T00:00:00Z",
                    "refreshed_at": "2026-06-26T06:05:00Z",
                },
            ]
        )

        self.assertEqual(payload["api_name_calls"], [{"name": "Freight Forecast", "count": 12}])
        self.assertEqual(payload["product_id_calls"], [{"name": "internal", "count": 7}])
        self.assertEqual(payload["refreshed_at"], "2026-06-26T06:05:00Z")

    def test_usage_stats_response_is_cacheable(self):
        original_url = dashboard_app.SUPABASE_URL
        original_key = dashboard_app.SUPABASE_SERVICE_ROLE_KEY
        original_fetch = dashboard_app.fetch_supabase_usage_snapshot

        dashboard_app.SUPABASE_URL = "https://example.supabase.co"
        dashboard_app.SUPABASE_SERVICE_ROLE_KEY = "test-key"
        dashboard_app.fetch_supabase_usage_snapshot = lambda: [
            {
                "dimension": "api_name",
                "name": "Freight Forecast",
                "call_count": 12,
                "window_start": "2026-05-27T00:00:00Z",
                "window_end": "2026-06-26T00:00:00Z",
                "refreshed_at": "2026-06-26T06:05:00Z",
            }
        ]

        try:
            client = dashboard_app.app.test_client()
            response = client.get("/api/usage_stats")
        finally:
            dashboard_app.SUPABASE_URL = original_url
            dashboard_app.SUPABASE_SERVICE_ROLE_KEY = original_key
            dashboard_app.fetch_supabase_usage_snapshot = original_fetch

        self.assertEqual(response.status_code, 200)
        self.assertIn("max-age=86400", response.headers["Cache-Control"])

    def test_dashboard_no_longer_queries_raw_log_table(self):
        app_source = pathlib.Path(__file__).with_name("app.py").read_text(encoding="utf-8")

        self.assertNotIn("/rest/v1/api_request_logs", app_source)
        self.assertNotIn("offset", app_source)
        self.assertNotIn("limit", app_source)

    def test_port_data_status_reads_status_file(self):
        original_path = dashboard_app.PORT_MONITOR_STATUS_PATH
        original_url = dashboard_app.PORT_MONITOR_STATUS_URL
        payload = {
            "generated_at_utc": "2026-08-25T12:00:00+00:00",
            "port_count": 1,
            "counts": {"ok": 1, "warning": 0, "error": 0, "other": 0},
            "ports": [{"port": "Savannah", "status": "ok"}],
        }

        with tempfile.TemporaryDirectory() as directory:
            status_path = pathlib.Path(directory) / "port_status.json"
            status_path.write_text(json.dumps(payload), encoding="utf-8")
            dashboard_app.PORT_MONITOR_STATUS_PATH = str(status_path)
            dashboard_app.PORT_MONITOR_STATUS_URL = ""

            try:
                client = dashboard_app.app.test_client()
                response = client.get("/api/port_data_status")
            finally:
                dashboard_app.PORT_MONITOR_STATUS_PATH = original_path
                dashboard_app.PORT_MONITOR_STATUS_URL = original_url

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["ports"][0]["port"], "Savannah")

    def test_ports_page_places_latest_month_after_latest_teu(self):
        client = dashboard_app.app.test_client()
        response = client.get("/ports")
        html = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertLess(html.index("Latest TEU"), html.index("Latest Month"))
        self.assertIn("formatMonth(port.last_successful_data_month)", html)

    def test_port_data_status_post_requires_token(self):
        original_token = dashboard_app.PORT_MONITOR_STATUS_TOKEN
        dashboard_app.PORT_MONITOR_STATUS_TOKEN = ""

        try:
            client = dashboard_app.app.test_client()
            response = client.post("/api/port_data_status", json={"ports": []})
        finally:
            dashboard_app.PORT_MONITOR_STATUS_TOKEN = original_token

        self.assertEqual(response.status_code, 503)

    def test_port_data_status_post_saves_status_file(self):
        original_path = dashboard_app.PORT_MONITOR_STATUS_PATH
        original_token = dashboard_app.PORT_MONITOR_STATUS_TOKEN
        payload = {
            "generated_at_utc": "2026-08-25T12:00:00+00:00",
            "port_count": 1,
            "counts": {"ok": 1, "warning": 0, "error": 0, "other": 0},
            "ports": [{"port": "Houston", "status": "ok"}],
        }

        with tempfile.TemporaryDirectory() as directory:
            status_path = pathlib.Path(directory) / "port_status.json"
            dashboard_app.PORT_MONITOR_STATUS_PATH = str(status_path)
            dashboard_app.PORT_MONITOR_STATUS_TOKEN = "test-token"

            try:
                client = dashboard_app.app.test_client()
                unauthorized = client.post(
                    "/api/port_data_status",
                    json=payload,
                    headers={"X-Port-Monitor-Token": "wrong-token"},
                )
                response = client.post(
                    "/api/port_data_status",
                    json=payload,
                    headers={"X-Port-Monitor-Token": "test-token"},
                )
            finally:
                dashboard_app.PORT_MONITOR_STATUS_PATH = original_path
                dashboard_app.PORT_MONITOR_STATUS_TOKEN = original_token

            saved = json.loads(status_path.read_text(encoding="utf-8"))

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(saved["ports"][0]["port"], "Houston")

    def test_automation_status_lists_expected_missing_rows(self):
        original_dir = dashboard_app.AUTOMATION_STATUS_DIR
        original_paths = dashboard_app.AUTOMATION_STATUS_PATHS
        original_load_port = dashboard_app.load_port_monitor_status

        with tempfile.TemporaryDirectory() as directory:
            dashboard_app.AUTOMATION_STATUS_DIR = directory
            dashboard_app.AUTOMATION_STATUS_PATHS = ""
            dashboard_app.load_port_monitor_status = lambda: {
                "generated_at_utc": "2026-08-25T12:00:00Z",
                "counts": {"ok": 2, "warning": 1, "error": 0, "other": 0},
                "ports": [
                    {"port": "Savannah", "status": "ok", "last_successful_data_month": "2026-06", "last_data_pull_utc": "2026-08-25T12:00:00Z"}
                ],
            }

            try:
                client = dashboard_app.app.test_client()
                response = client.get("/api/automation_status")
            finally:
                dashboard_app.AUTOMATION_STATUS_DIR = original_dir
                dashboard_app.AUTOMATION_STATUS_PATHS = original_paths
                dashboard_app.load_port_monitor_status = original_load_port

        payload = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["counts"]["warning"], 1)
        self.assertTrue(any(item["automation_id"] == "diesel_prices" and item["status"] == "missing" for item in payload["automations"]))
        self.assertTrue(any(item["automation_id"] == "port_data_monitor" and item["status"] == "warning" for item in payload["automations"]))
        self.assertTrue(all(item["next_run_utc"] for item in payload["automations"]))

    def test_configured_next_run_uses_local_daily_and_weekly_times(self):
        wednesday_after_freightwaves = datetime(2026, 9, 16, 18, 0, tzinfo=timezone.utc)
        self.assertEqual(
            dashboard_app.configured_next_run_utc("ata_reports", wednesday_after_freightwaves),
            "2026-09-17T12:00:00Z",
        )
        self.assertEqual(
            dashboard_app.configured_next_run_utc("aar_weekly_rail", wednesday_after_freightwaves),
            "2026-09-17T10:00:00Z",
        )
        self.assertEqual(
            dashboard_app.configured_next_run_utc("freightwaves_sonar", wednesday_after_freightwaves),
            "2026-09-23T11:30:00Z",
        )
        self.assertEqual(
            dashboard_app.configured_next_run_utc("ata_reports", datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)),
            "2026-12-02T13:00:00Z",
        )

    def test_automation_status_post_saves_status_file(self):
        original_dir = dashboard_app.AUTOMATION_STATUS_DIR
        original_token = dashboard_app.AUTOMATION_STATUS_TOKEN

        with tempfile.TemporaryDirectory() as directory:
            dashboard_app.AUTOMATION_STATUS_DIR = directory
            dashboard_app.AUTOMATION_STATUS_TOKEN = "test-token"

            try:
                client = dashboard_app.app.test_client()
                unauthorized = client.post(
                    "/api/automation_status",
                    json={"automation_id": "diesel_prices", "automation": "Diesel Prices", "status": "ok"},
                    headers={"Authorization": "Bearer wrong-token"},
                )
                response = client.post(
                    "/api/automation_status",
                    json={"automation_id": "diesel_prices", "automation": "Diesel Prices", "status": "ok"},
                    headers={"Authorization": "Bearer test-token"},
                )
            finally:
                dashboard_app.AUTOMATION_STATUS_DIR = original_dir
                dashboard_app.AUTOMATION_STATUS_TOKEN = original_token

            saved = json.loads((pathlib.Path(directory) / "diesel_prices.json").read_text(encoding="utf-8"))

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(saved["automation_id"], "diesel_prices")

    def test_automation_status_detail_reads_posted_payload(self):
        original_dir = dashboard_app.AUTOMATION_STATUS_DIR
        original_paths = dashboard_app.AUTOMATION_STATUS_PATHS
        original_load_port = dashboard_app.load_port_monitor_status

        with tempfile.TemporaryDirectory() as directory:
            status_path = pathlib.Path(directory) / "freightwaves_sonar.json"
            status_path.write_text(json.dumps({
                "automation_id": "freightwaves_sonar",
                "automation": "FreightWaves SONAR API",
                "status": "ok",
                "cadence": "weekly",
                "latest_data_period": "2026-08-25",
            }), encoding="utf-8")
            dashboard_app.AUTOMATION_STATUS_DIR = directory
            dashboard_app.AUTOMATION_STATUS_PATHS = ""
            dashboard_app.load_port_monitor_status = lambda: {"counts": {"ok": 0, "warning": 0, "error": 0, "other": 0}, "ports": []}

            try:
                client = dashboard_app.app.test_client()
                response = client.get("/api/automation_status/freightwaves_sonar")
            finally:
                dashboard_app.AUTOMATION_STATUS_DIR = original_dir
                dashboard_app.AUTOMATION_STATUS_PATHS = original_paths
                dashboard_app.load_port_monitor_status = original_load_port

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["latest_data_period"], "2026-08-25")

    def test_automation_control_fails_closed_when_not_configured(self):
        original_url = dashboard_app.AUTOMATION_CONTROL_URL
        original_control_token = dashboard_app.AUTOMATION_CONTROL_TOKEN
        original_operator_token = dashboard_app.AUTOMATION_OPERATOR_TOKEN
        dashboard_app.AUTOMATION_CONTROL_URL = ""
        dashboard_app.AUTOMATION_CONTROL_TOKEN = ""
        dashboard_app.AUTOMATION_OPERATOR_TOKEN = ""

        try:
            client = dashboard_app.app.test_client()
            response = client.post("/api/automation_control/diesel_prices/run")
        finally:
            dashboard_app.AUTOMATION_CONTROL_URL = original_url
            dashboard_app.AUTOMATION_CONTROL_TOKEN = original_control_token
            dashboard_app.AUTOMATION_OPERATOR_TOKEN = original_operator_token

        self.assertEqual(response.status_code, 503)

    def test_automation_control_requires_operator_token(self):
        original_url = dashboard_app.AUTOMATION_CONTROL_URL
        original_control_token = dashboard_app.AUTOMATION_CONTROL_TOKEN
        original_operator_token = dashboard_app.AUTOMATION_OPERATOR_TOKEN
        dashboard_app.AUTOMATION_CONTROL_URL = "http://127.0.0.1:5015"
        dashboard_app.AUTOMATION_CONTROL_TOKEN = "control-token"
        dashboard_app.AUTOMATION_OPERATOR_TOKEN = "operator-token"

        try:
            client = dashboard_app.app.test_client()
            response = client.post(
                "/api/automation_control/diesel_prices/run",
                headers={"X-Automation-Operator-Token": "wrong-token"},
            )
        finally:
            dashboard_app.AUTOMATION_CONTROL_URL = original_url
            dashboard_app.AUTOMATION_CONTROL_TOKEN = original_control_token
            dashboard_app.AUTOMATION_OPERATOR_TOKEN = original_operator_token

        self.assertEqual(response.status_code, 401)

    def test_stream_failure_classification_by_component(self):
        self.assertIsNone(dashboard_app.classify_stream_failure("api_testing", {"status": "HTTP 200"}))
        self.assertIsNone(dashboard_app.classify_stream_failure("api_testing", {"status": "PASS", "statusCode": 200}))
        self.assertIsNone(dashboard_app.classify_stream_failure("api_testing", {"ok": True, "status": "PASS"}))
        self.assertIsNone(dashboard_app.classify_stream_failure("api_testing", {"status": "PASS", "status_code": "200"}))
        self.assertEqual(
            dashboard_app.classify_stream_failure("api_testing", {"status": "HTTP 500"}),
            "api_non_200",
        )
        self.assertEqual(
            dashboard_app.classify_stream_failure("api_testing", {"status": "FAIL", "statusCode": 404}),
            "api_non_200",
        )
        self.assertEqual(
            dashboard_app.classify_stream_failure("folder_monitor", {"status": "worker_health_failed"}),
            "folder_monitor_failure",
        )
        self.assertIsNone(dashboard_app.classify_stream_failure("folder_monitor", {"status": "modified_file"}))
        self.assertEqual(
            dashboard_app.classify_stream_failure("ftp_transfer", {"status": "not_authenticated"}),
            "ftp_mailbox_failure",
        )
        self.assertEqual(
            dashboard_app.classify_stream_failure("ftp_transfer", {"status": "script_timeout"}),
            "ftp_failure",
        )
        self.assertIsNone(dashboard_app.classify_stream_failure("ftp_transfer", {"status": "script_ran"}))

    def test_api_health_template_colors_pass_and_fail_statuses(self):
        source = pathlib.Path("templates/index.html").read_text(encoding="utf-8")

        self.assertIn("const rawStatus = String(data.status || '').trim();", source)
        self.assertIn("const normalizedStatus = rawStatus.toLowerCase();", source)
        self.assertIn("data.statusCode ?? data.status_code ?? data.httpStatus ?? data.http_status", source)
        self.assertIn("normalizedStatus === 'pass'", source)
        self.assertIn("statusCode === 200", source)
        self.assertIn("const statusColor = apiCheckOk ? 'text-green-600' : 'text-red-600';", source)

    def test_work_status_tracks_ftp_email_and_success_evidence(self):
        original_state = dashboard_app.STREAM_OBSERVABILITY_STATE
        original_reachability = dashboard_app.summarize_stream_reachability

        dashboard_app.STREAM_OBSERVABILITY_STATE = {}
        dashboard_app.summarize_stream_reachability = lambda url: "ok"
        try:
            dashboard_app.update_stream_observability(
                "ftp_transfer",
                {
                    "status": "authenticated",
                    "timestamp": dashboard_app.dashboard_utc_now(),
                },
            )
            dashboard_app.update_stream_observability(
                "ftp_transfer",
                {
                    "status": "poll_completed",
                    "message": "Mailbox poll completed",
                    "timestamp": dashboard_app.dashboard_utc_now(),
                    "email": {
                        "subject": "Daily FTP report",
                        "sender": "reports@example.com",
                        "receivedDateTime": "2026-08-31T12:30:00Z",
                    },
                },
            )

            payload = dashboard_app.build_work_status_payload()["ftp_transfer"]
        finally:
            dashboard_app.STREAM_OBSERVABILITY_STATE = original_state
            dashboard_app.summarize_stream_reachability = original_reachability

        self.assertEqual(payload["service_status"], "ok")
        self.assertEqual(payload["work_status"], "ok")
        self.assertEqual(payload["latest_email"]["subject"], "Daily FTP report")
        self.assertEqual(payload["latest_email"]["received_at"], "2026-08-31T12:30:00Z")

    def test_ftp_transfer_error_is_not_masked_by_later_poll_completion(self):
        original_state = dashboard_app.STREAM_OBSERVABILITY_STATE
        original_reachability = dashboard_app.summarize_stream_reachability

        dashboard_app.STREAM_OBSERVABILITY_STATE = {}
        dashboard_app.summarize_stream_reachability = lambda url: "ok"
        try:
            dashboard_app.update_stream_observability(
                "ftp_transfer",
                {"status": "authenticated", "timestamp": "2026-09-03T12:00:00Z"},
            )
            dashboard_app.update_stream_observability(
                "ftp_transfer",
                {"status": "script_failed", "message": "Transfer failed", "timestamp": "2026-09-03T12:01:00Z"},
            )
            dashboard_app.update_stream_observability(
                "ftp_transfer",
                {"status": "poll_completed", "message": "Mailbox poll completed", "timestamp": "2026-09-03T12:02:00Z"},
            )

            payload = dashboard_app.build_work_status_payload()["ftp_transfer"]
        finally:
            dashboard_app.STREAM_OBSERVABILITY_STATE = original_state
            dashboard_app.summarize_stream_reachability = original_reachability

        self.assertEqual(payload["work_status"], "error")
        self.assertEqual(payload["reason"], "Most recent transfer signal is an error.")

    def test_ftp_recovered_legacy_mailbox_error_clears_without_an_upload(self):
        probe = {
            "authenticated": True,
            "timestamp": "2026-12-04T14:00:00Z",
            "last_poll_success": "2026-12-04T13:59:01.500000Z",
            "last_transfer_success": "2026-12-02T12:00:00Z",
            "last_transfer_error": {
                "status": "not_authenticated",
                "message": "Authentication timed out",
                "timestamp": "2026-12-04T13:59:01.100000Z",
            },
        }
        with (
            patch.object(dashboard_app, "FTP_EMAIL_STATUS_URL", "ftp-status"),
            patch.object(dashboard_app, "fetch_json_with_token", return_value=probe),
            patch.object(dashboard_app, "STREAM_OBSERVABILITY_STATE", {}),
            patch.object(dashboard_app, "notify_dashboard_failure") as notify,
            patch.object(dashboard_app, "summarize_stream_reachability", return_value="ok"),
        ):
            dashboard_app.monitor_ftp_status_once()
            notify.assert_not_called()
            payload = dashboard_app.build_ftp_observability(
                dashboard_app.STREAM_OBSERVABILITY_STATE["ftp_transfer"], probe["timestamp"]
            )
        self.assertEqual(payload["work_status"], "ok")
        self.assertIsNone(payload["last_error_utc"])

    def test_ftp_poll_recovery_leaves_upload_alert_active_and_independent(self):
        probe = {
            "authenticated": True,
            "timestamp": "2026-12-04T14:00:00Z",
            "last_poll_success": "2026-12-04T13:59:00Z",
            "last_mailbox_error": {"status": "mailbox_poll_failed", "timestamp": "2026-12-04T13:58:00Z"},
            "last_transfer_error": {"status": "transfer_failed", "timestamp": "2026-12-04T13:57:00Z"},
        }
        with (
            patch.object(dashboard_app, "FTP_EMAIL_STATUS_URL", "ftp-status"),
            patch.object(dashboard_app, "fetch_json_with_token", return_value=probe),
            patch.object(dashboard_app, "STREAM_OBSERVABILITY_STATE", {}),
            patch.object(dashboard_app, "notify_dashboard_failure") as notify,
        ):
            dashboard_app.monitor_ftp_status_once()
            notify.assert_called_once_with("ftp_failure", "ftp_transfer")
            notify.reset_mock()
            dashboard_app.process_component_payload("ftp_transfer", {
                "status": "not_authenticated", "timestamp": "2026-12-04T13:58:30Z",
            })
            notify.assert_not_called()
            dashboard_app.process_component_payload("ftp_transfer", {
                "status": "mailbox_poll_failed", "timestamp": "2026-12-04T14:01:00Z",
            })
            notify.assert_called_once_with("ftp_mailbox_failure", "ftp_transfer")

    def test_ftp_status_monitor_alerts_on_reported_transfer_failure(self):
        original_url = dashboard_app.FTP_EMAIL_STATUS_URL
        original_fetch = dashboard_app.fetch_json_with_token
        original_notify = dashboard_app.notify_dashboard_failure
        original_state = dashboard_app.STREAM_OBSERVABILITY_STATE
        original_failures = dashboard_app.FTP_STATUS_MONITOR_FAILURES
        alerts = []

        dashboard_app.FTP_EMAIL_STATUS_URL = "http://ftptransfer:5000/status"
        dashboard_app.fetch_json_with_token = lambda url, token: {
            "authenticated": True,
            "timestamp": "2026-09-03T12:00:00Z",
            "last_transfer_error": {
                "status": "script_timeout",
                "message": "Transfer timed out",
                "timestamp": "2026-09-03T12:00:00Z",
            },
        }
        dashboard_app.notify_dashboard_failure = lambda reason, component, force=False: alerts.append((reason, component))
        dashboard_app.STREAM_OBSERVABILITY_STATE = {}
        dashboard_app.FTP_STATUS_MONITOR_FAILURES = 0
        try:
            dashboard_app.monitor_ftp_status_once()
        finally:
            dashboard_app.FTP_EMAIL_STATUS_URL = original_url
            dashboard_app.fetch_json_with_token = original_fetch
            dashboard_app.notify_dashboard_failure = original_notify
            dashboard_app.STREAM_OBSERVABILITY_STATE = original_state
            dashboard_app.FTP_STATUS_MONITOR_FAILURES = original_failures

        self.assertIn(("ftp_failure", "ftp_transfer"), alerts)

    def test_ftp_status_monitor_ignores_error_recovered_by_later_transfer(self):
        original_url = dashboard_app.FTP_EMAIL_STATUS_URL
        original_fetch = dashboard_app.fetch_json_with_token
        original_notify = dashboard_app.notify_dashboard_failure
        original_state = dashboard_app.STREAM_OBSERVABILITY_STATE
        alerts = []

        dashboard_app.FTP_EMAIL_STATUS_URL = "http://ftptransfer:5000/status"
        dashboard_app.fetch_json_with_token = lambda url, token: {
            "authenticated": True,
            "timestamp": "2026-09-15T12:00:00Z",
            "last_transfer_success": "2026-09-15T11:00:00Z",
            "last_transfer_error": {
                "status": "script_failed",
                "message": "Previous transfer failed",
                "timestamp": "2026-09-15T10:00:00Z",
            },
        }
        dashboard_app.notify_dashboard_failure = lambda reason, component, force=False: alerts.append((reason, component))
        dashboard_app.STREAM_OBSERVABILITY_STATE = {}
        try:
            dashboard_app.monitor_ftp_status_once()
        finally:
            dashboard_app.FTP_EMAIL_STATUS_URL = original_url
            dashboard_app.fetch_json_with_token = original_fetch
            dashboard_app.notify_dashboard_failure = original_notify
            dashboard_app.STREAM_OBSERVABILITY_STATE = original_state

        self.assertNotIn(("ftp_failure", "ftp_transfer"), alerts)

    def test_folder_monitor_work_status_requires_success_evidence(self):
        original_state = dashboard_app.STREAM_OBSERVABILITY_STATE
        original_fetch_text = dashboard_app.fetch_text_status_safely
        original_fetch_json = dashboard_app.fetch_json

        dashboard_app.STREAM_OBSERVABILITY_STATE = {}
        dashboard_app.fetch_text_status_safely = lambda url: "pong"
        dashboard_app.fetch_json = lambda url: {"status": "ok"}
        try:
            dashboard_app.update_stream_observability(
                "folder_monitor",
                {
                    "status": "modified_file",
                    "timestamp": dashboard_app.dashboard_utc_now(),
                },
            )
            warning_payload = dashboard_app.build_work_status_payload()["folder_monitor"]

            dashboard_app.update_stream_observability(
                "folder_monitor",
                {
                    "status": "success",
                    "message": "Folder automation completed",
                    "timestamp": dashboard_app.dashboard_utc_now(),
                },
            )
            ok_payload = dashboard_app.build_work_status_payload()["folder_monitor"]
        finally:
            dashboard_app.STREAM_OBSERVABILITY_STATE = original_state
            dashboard_app.fetch_text_status_safely = original_fetch_text
            dashboard_app.fetch_json = original_fetch_json

        self.assertEqual(warning_payload["service_status"], "ok")
        self.assertEqual(warning_payload["work_status"], "warning")
        self.assertEqual(ok_payload["work_status"], "ok")

    def test_zoom_notification_uses_low_detail_payload_and_dedupes(self):
        original_url = dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL
        original_token = dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN
        original_cache = dashboard_app.ZOOM_NOTIFICATION_CACHE
        original_send = dashboard_app.send_zoom_fields_message
        sent = []

        dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL = "https://zoom.example/webhook"
        dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN = "test-token"
        dashboard_app.ZOOM_NOTIFICATION_CACHE = {}
        dashboard_app.send_zoom_fields_message = lambda url, token, fields: sent.append(fields)

        try:
            first = dashboard_app.notify_dashboard_failure("api_non_200", "api_testing")
            second = dashboard_app.notify_dashboard_failure("api_non_200", "api_testing")
        finally:
            dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL = original_url
            dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN = original_token
            dashboard_app.ZOOM_NOTIFICATION_CACHE = original_cache
            dashboard_app.send_zoom_fields_message = original_send

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["Alert"], "API Dashboard failure")
        self.assertEqual(sent[0]["Component"], "api_testing")
        self.assertEqual(sent[0]["Reason"], "api_non_200")
        self.assertEqual(sent[0]["Detail"], "An API endpoint check failed.")
        self.assertEqual(sent[0]["Dashboard"], dashboard_app.DASHBOARD_BASE_URL + "/")
        self.assertNotIn("url", sent[0])
        self.assertNotIn("path", sent[0])
        self.assertNotIn("file", sent[0])

    def test_freightwaves_alert_summarizes_status_and_links_to_saved_run(self):
        client = dashboard_app.app.test_client()
        payload = {
            "automation_id": "freightwaves_sonar", "status": "error", "failure_count": 12,
            "latest_data_period": "2026-12-08", "failure_detail": "sensitive raw exception",
            "detail_url": "https://untrusted.example/",
            "series_results": [{"http_status": 401, "url": "https://api.example/private"}] * 12,
        }
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(dashboard_app, "AUTOMATION_STATUS_DIR", folder),
            patch.object(dashboard_app, "AUTOMATION_STATUS_TOKEN", "test-token"),
            patch.object(dashboard_app, "zoom_notifications_configured", return_value=True),
            patch.object(dashboard_app, "ZOOM_NOTIFICATION_CACHE", {}),
            patch.object(dashboard_app, "send_zoom_fields_message") as send,
        ):
            response = client.post("/api/automation_status", json=payload, headers={"Authorization": "Bearer test-token"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(client.get("/api/automation_status/freightwaves_sonar").get_json()["status"], "error")
            fields = send.call_args.args[2]
            self.assertEqual(fields["Dashboard"], dashboard_app.DASHBOARD_BASE_URL + "/automations/freightwaves_sonar")
            self.assertEqual(fields["Detail"], "12 failures reported. HTTP 401 Unauthorized on 12 of 12 series. Latest stored data is 2026-12-08.")

    def test_zoom_alert_test_requires_operator_token_and_allow_list(self):
        original_operator_token = dashboard_app.AUTOMATION_OPERATOR_TOKEN
        original_url = dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL
        original_token = dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN
        original_send = dashboard_app.send_zoom_fields_message
        sent = []

        dashboard_app.AUTOMATION_OPERATOR_TOKEN = "operator-token"
        dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL = "https://zoom.example/webhook"
        dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN = "test-token"
        dashboard_app.send_zoom_fields_message = lambda url, token, fields: sent.append(fields)

        try:
            client = dashboard_app.app.test_client()
            unauthorized = client.post("/api/zoom_alert_test/api_testing")
            unsupported = client.post(
                "/api/zoom_alert_test/raw_path",
                headers={"X-Automation-Operator-Token": "operator-token"},
            )
            response = client.post(
                "/api/zoom_alert_test/api_testing",
                headers={"X-Automation-Operator-Token": "operator-token"},
            )
        finally:
            dashboard_app.AUTOMATION_OPERATOR_TOKEN = original_operator_token
            dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL = original_url
            dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN = original_token
            dashboard_app.send_zoom_fields_message = original_send

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(unsupported.status_code, 400)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "sent")
        self.assertEqual(sent[0]["Component"], "api_testing")
        self.assertEqual(sent[0]["Reason"], "api_non_200_test")

    def test_daily_status_digest_uses_summary_payload(self):
        original_collect = dashboard_app.collect_daily_system_statuses
        dashboard_app.collect_daily_system_statuses = lambda: {
            "API testing": "ok (24/24 passing)",
            "Folder monitor": "ok",
            "FTP transfer": "ok",
        }

        try:
            fields = dashboard_app.build_daily_status_digest_fields()
        finally:
            dashboard_app.collect_daily_system_statuses = original_collect

        self.assertEqual(fields["Alert"], "API Dashboard daily status")
        self.assertEqual(fields["API testing"], "ok (24/24 passing)")
        self.assertEqual(fields["Folder monitor"], "ok")
        self.assertEqual(fields["FTP transfer"], "ok")
        self.assertNotIn("url", fields)
        self.assertNotIn("path", fields)
        self.assertNotIn("file", fields)

    def test_daily_status_schedule_is_weekdays_after_configured_time_once_per_day(self):
        original_state_path = dashboard_app.DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH
        original_send = dashboard_app.send_daily_status_digest
        sent = []

        with tempfile.TemporaryDirectory() as directory:
            dashboard_app.DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH = str(pathlib.Path(directory) / "daily_state.json")
            dashboard_app.send_daily_status_digest = lambda: sent.append("sent") or True

            try:
                before_time = dashboard_app.maybe_send_scheduled_daily_status(datetime(2026, 8, 31, 7, 59, tzinfo=timezone.utc))
                first = dashboard_app.maybe_send_scheduled_daily_status(datetime(2026, 8, 31, 8, 0, tzinfo=timezone.utc))
                second = dashboard_app.maybe_send_scheduled_daily_status(datetime(2026, 8, 31, 9, 0, tzinfo=timezone.utc))
                saturday = dashboard_app.maybe_send_scheduled_daily_status(datetime(2026, 9, 5, 9, 0, tzinfo=timezone.utc))
            finally:
                dashboard_app.DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH = original_state_path
                dashboard_app.send_daily_status_digest = original_send

        self.assertFalse(before_time)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertFalse(saturday)
        self.assertEqual(sent, ["sent"])

    def test_zoom_daily_status_test_requires_operator_token(self):
        original_operator_token = dashboard_app.AUTOMATION_OPERATOR_TOKEN
        original_url = dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL
        original_token = dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN
        original_send = dashboard_app.send_zoom_fields_message
        original_collect = dashboard_app.collect_daily_system_statuses
        sent = []

        dashboard_app.AUTOMATION_OPERATOR_TOKEN = "operator-token"
        dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL = "https://zoom.example/webhook"
        dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN = "test-token"
        dashboard_app.collect_daily_system_statuses = lambda: {"API testing": "ok"}
        dashboard_app.send_zoom_fields_message = lambda url, token, fields: sent.append(fields)

        try:
            client = dashboard_app.app.test_client()
            unauthorized = client.post("/api/zoom_daily_status_test")
            response = client.post(
                "/api/zoom_daily_status_test",
                headers={"X-Automation-Operator-Token": "operator-token"},
            )
        finally:
            dashboard_app.AUTOMATION_OPERATOR_TOKEN = original_operator_token
            dashboard_app.DASHBOARD_ZOOM_WEBHOOK_URL = original_url
            dashboard_app.DASHBOARD_ZOOM_WEBHOOK_TOKEN = original_token
            dashboard_app.send_zoom_fields_message = original_send
            dashboard_app.collect_daily_system_statuses = original_collect

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "sent")
        self.assertEqual(sent[0]["Alert"], "API Dashboard daily status")


if __name__ == "__main__":
    unittest.main()
