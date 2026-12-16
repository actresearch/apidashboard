import os
import json
import glob
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Flask, Response, render_template, jsonify, make_response, request, stream_with_context

app = Flask(__name__)
API_HEALTH_STREAM_URL = os.getenv(
    "API_HEALTH_STREAM_URL",
    "http://192.168.1.17:5002/stream",
)
WATCHDOG_STREAM_URL = os.getenv(
    "WATCHDOG_STREAM_URL",
    "http://192.168.1.17:8001/stream",
)
FTP_STREAM_URL = os.getenv(
    "FTP_STREAM_URL",
    "http://192.168.1.17:5000/stream",
)
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
SUPABASE_USAGE_SNAPSHOT_TABLE = os.getenv(
    "SUPABASE_USAGE_SNAPSHOT_TABLE",
    "api_usage_stats_snapshot",
)
USAGE_STATS_CACHE_SECONDS = int(os.getenv("USAGE_STATS_CACHE_SECONDS", "86400"))
PORT_MONITOR_STATUS_PATH = os.getenv(
    "PORT_MONITOR_STATUS_PATH",
    "/app/logs/Major US Port Data Monitor.status.json",
)
PORT_MONITOR_STATUS_URL = os.getenv("PORT_MONITOR_STATUS_URL")
PORT_MONITOR_STATUS_TOKEN = os.getenv("PORT_MONITOR_STATUS_TOKEN", "")
AUTOMATION_STATUS_DIR = os.getenv("AUTOMATION_STATUS_DIR", "/app/logs/automations")
AUTOMATION_STATUS_PATHS = os.getenv("AUTOMATION_STATUS_PATHS", "")
AUTOMATION_STATUS_TOKEN = os.getenv("AUTOMATION_STATUS_TOKEN", "")
AUTOMATION_CONTROL_URL = os.getenv("AUTOMATION_CONTROL_URL", "")
AUTOMATION_CONTROL_TOKEN = os.getenv("AUTOMATION_CONTROL_TOKEN", "")
AUTOMATION_OPERATOR_TOKEN = os.getenv("AUTOMATION_OPERATOR_TOKEN", "")
DASHBOARD_ZOOM_WEBHOOK_URL = os.getenv("DASHBOARD_ZOOM_WEBHOOK_URL", "")
DASHBOARD_ZOOM_WEBHOOK_TOKEN = os.getenv("DASHBOARD_ZOOM_WEBHOOK_TOKEN", "")
DASHBOARD_BASE_URL = os.getenv("DASHBOARD_BASE_URL", "http://192.168.1.17:5005").rstrip("/")
DASHBOARD_ZOOM_DEDUPE_SECONDS = int(os.getenv("DASHBOARD_ZOOM_DEDUPE_SECONDS", "1800"))
DASHBOARD_ZOOM_DAILY_STATUS_ENABLED = os.getenv("DASHBOARD_ZOOM_DAILY_STATUS_ENABLED", "1").lower() in {"1", "true", "yes", "on"}
DASHBOARD_ZOOM_DAILY_STATUS_TIME = os.getenv("DASHBOARD_ZOOM_DAILY_STATUS_TIME", "08:00")
DASHBOARD_ZOOM_DAILY_STATUS_TZ = os.getenv("DASHBOARD_ZOOM_DAILY_STATUS_TZ", "America/New_York")
DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH = os.getenv(
    "DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH",
    "/app/logs/zoom_daily_status_state.json",
)
WORK_STATUS_STALE_MINUTES = int(os.getenv("WORK_STATUS_STALE_MINUTES", "120"))
FTP_EMAIL_STATUS_URL = os.getenv("FTP_EMAIL_STATUS_URL", "")
FTP_EMAIL_STATUS_TOKEN = os.getenv("FTP_EMAIL_STATUS_TOKEN", "")
FTP_STATUS_MONITOR_INTERVAL = max(30, int(os.getenv("FTP_STATUS_MONITOR_INTERVAL", "60")))
STREAM_PROXY_ALERT_AFTER_FAILURES = int(os.getenv("STREAM_PROXY_ALERT_AFTER_FAILURES", "3"))
ZOOM_NOTIFICATION_CACHE = {}
STREAM_OBSERVABILITY_STATE = {}
STREAM_OBSERVABILITY_LOCK = threading.Lock()
STREAM_PROXY_FAILURES = {}
DAILY_STATUS_THREAD_STARTED = False
FTP_STATUS_MONITOR_THREAD_STARTED = False
FTP_STATUS_MONITOR_FAILURES = 0
EXPECTED_AUTOMATIONS = [
    {"automation_id": "port_data_monitor", "automation": "Major Port Data Monitor", "cadence": "daily", "detail_url": "/ports"},
    {"automation_id": "aar_weekly_rail", "automation": "AAR Weekly Rail Feed", "cadence": "weekly"},
    {"automation_id": "diesel_prices", "automation": "Diesel Prices EIA Collection", "cadence": "daily"},
    {"automation_id": "ata_reports", "automation": "ATA Reports", "cadence": "daily"},
    {"automation_id": "bts_transborder", "automation": "BTS TransBorder Raw Data", "cadence": "daily"},
    {"automation_id": "freightwaves_sonar", "automation": "FreightWaves SONAR API", "cadence": "weekly"},
]
AUTOMATION_SCHEDULE_TIME_ZONE = "America/Indianapolis"
# Local Windows Task Scheduler start times. weekday uses Monday=0.
AUTOMATION_SCHEDULES = {
    "diesel_prices": {"hour": 5, "minute": 0},
    "aar_weekly_rail": {"weekday": 3, "hour": 6, "minute": 0},
    "port_data_monitor": {"hour": 7, "minute": 0},
    "ata_reports": {"hour": 8, "minute": 0},
    "bts_transborder": {"hour": 8, "minute": 30},
    "freightwaves_sonar": {"weekday": 2, "hour": 7, "minute": 30},
}


def configured_next_run_utc(automation_id, now_utc=None):
    schedule = AUTOMATION_SCHEDULES.get(automation_id)
    if schedule is None:
        return None
    local_zone = ZoneInfo(AUTOMATION_SCHEDULE_TIME_ZONE)
    now_local = (now_utc or datetime.now(timezone.utc)).astimezone(local_zone)
    candidate = now_local.replace(
        hour=schedule["hour"], minute=schedule["minute"], second=0, microsecond=0
    )
    if "weekday" in schedule:
        candidate += timedelta(days=(schedule["weekday"] - now_local.weekday()) % 7)
        if candidate <= now_local:
            candidate += timedelta(days=7)
    elif candidate <= now_local:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

@app.route('/')
def dashboard():
    return render_template('index.html')


@app.route('/ports')
def ports_dashboard():
    return render_template('ports.html')


@app.route('/automations/<automation_id>')
def automation_detail(automation_id):
    return render_template('automation_detail.html', automation_id=automation_id)


@app.route('/api/automation_control/<automation_id>/<action>', methods=['POST'])
def automation_control(automation_id, action):
    if action not in {"open-location", "run"}:
        return jsonify({"error": "Unsupported automation control action"}), 400
    if not AUTOMATION_CONTROL_URL or not AUTOMATION_CONTROL_TOKEN or not AUTOMATION_OPERATOR_TOKEN:
        return jsonify({
            "error": "Automation control is not configured",
            "setup_hint": (
                "Set AUTOMATION_CONTROL_URL, AUTOMATION_CONTROL_TOKEN, and "
                "AUTOMATION_OPERATOR_TOKEN for the dashboard service."
            ),
        }), 503

    provided = request.headers.get("X-Automation-Operator-Token", "")
    if provided != AUTOMATION_OPERATOR_TOKEN:
        return jsonify({"error": "Invalid automation operator token"}), 401

    target_url = (
        f"{AUTOMATION_CONTROL_URL.rstrip('/')}/automations/"
        f"{urllib.parse.quote(automation_id)}/{action}"
    )
    proxy_request = urllib.request.Request(
        target_url,
        method="POST",
        data=b"{}",
        headers={
            "Authorization": f"Bearer {AUTOMATION_CONTROL_TOKEN}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "ACT-API-Dashboard/1.0",
        },
    )
    try:
        with urllib.request.urlopen(proxy_request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
            return jsonify(payload), response.status
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            payload = {"error": str(e)}
        return jsonify(payload), e.code
    except Exception as e:
        return jsonify({
            "error": "Unable to reach automation control agent",
            "detail": str(e),
        }), 502


@app.route('/api/zoom_alert_test/<component>', methods=['POST'])
def zoom_alert_test(component):
    if not AUTOMATION_OPERATOR_TOKEN:
        return jsonify({
            "error": "Zoom alert testing is not configured",
            "setup_hint": "Set AUTOMATION_OPERATOR_TOKEN before allowing dashboard-triggered test alerts.",
        }), 503

    provided = request.headers.get("X-Automation-Operator-Token", "")
    if provided != AUTOMATION_OPERATOR_TOKEN:
        return jsonify({"error": "Invalid automation operator token"}), 401

    test_cases = {
        "api_testing": ("api_non_200_test", "api_testing"),
        "folder_monitor": ("folder_monitor_failure_test", "folder_monitor"),
        "ftp_transfer": ("ftp_failure_test", "ftp_transfer"),
        "usage_stats": ("usage_stats_load_test", "usage_stats"),
        "port_data_monitor": ("port_status_error_test", "port_data_monitor"),
        "automation_status": ("automation_status_missing_test", "automation_status"),
    }
    if component not in test_cases:
        return jsonify({
            "error": "Unsupported Zoom alert test component",
            "supported_components": sorted(test_cases),
        }), 400

    reason, alert_component = test_cases[component]
    sent = notify_dashboard_failure(reason, alert_component, force=True)
    return jsonify({
        "status": "sent" if sent else "not_sent",
        "component": alert_component,
        "reason": reason,
        "zoom_notifications": "configured" if zoom_notifications_configured() else "not_configured",
    }), 200 if sent else 503


@app.route('/api/zoom_daily_status_test', methods=['POST'])
def zoom_daily_status_test():
    if not AUTOMATION_OPERATOR_TOKEN:
        return jsonify({
            "error": "Zoom daily status testing is not configured",
            "setup_hint": "Set AUTOMATION_OPERATOR_TOKEN before allowing dashboard-triggered test alerts.",
        }), 503

    provided = request.headers.get("X-Automation-Operator-Token", "")
    if provided != AUTOMATION_OPERATOR_TOKEN:
        return jsonify({"error": "Invalid automation operator token"}), 401

    sent = send_daily_status_digest(force=True)
    return jsonify({
        "status": "sent" if sent else "not_sent",
        "zoom_notifications": "configured" if zoom_notifications_configured() else "not_configured",
    }), 200 if sent else 503


@app.route('/health')
def health():
    return jsonify({
        "status": "ok",
        "zoom_notifications": "configured" if zoom_notifications_configured() else "not_configured",
        "zoom_daily_status": "enabled" if DASHBOARD_ZOOM_DAILY_STATUS_ENABLED else "disabled",
    })


@app.route('/api-health/stream')
def api_health_stream():
    return stream_proxy(API_HEALTH_STREAM_URL)


@app.route('/watchdog/stream')
def watchdog_stream():
    return stream_proxy(WATCHDOG_STREAM_URL)


@app.route('/ftp/stream')
def ftp_stream():
    return stream_proxy(FTP_STREAM_URL)


@app.route('/api/work_status')
def api_work_status():
    return jsonify(build_work_status_payload())


def stream_proxy(upstream_url):
    def relay_stream():
        while True:
            try:
                with urllib.request.urlopen(upstream_url, timeout=70) as upstream:
                    STREAM_PROXY_FAILURES[stream_component_name(upstream_url)] = 0
                    event_name = "message"
                    for line in upstream:
                        inspect_stream_line(upstream_url, event_name, line)
                        if line.startswith(b"event:"):
                            event_name = line.decode("utf-8", errors="replace").split(":", 1)[1].strip() or "message"
                        elif line.strip() == b"":
                            event_name = "message"
                        yield line
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                message = str(e).replace("\n", " ")
                component = stream_component_name(upstream_url)
                failures = STREAM_PROXY_FAILURES.get(component, 0) + 1
                STREAM_PROXY_FAILURES[component] = failures
                if failures >= STREAM_PROXY_ALERT_AFTER_FAILURES:
                    notify_dashboard_failure("stream_proxy", component)
                yield f"event: error\ndata: {message}\n\n".encode("utf-8")

    return Response(
        stream_with_context(relay_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )

@app.route('/api/usage_stats')
def api_usage_stats():
    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        notify_dashboard_failure("usage_stats_config", "usage_stats")
        return jsonify({
            "error": "Supabase environment variables are not configured",
            "setup_hint": "Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY for the dashboard service.",
        }), 500

    try:
        rows = fetch_supabase_usage_snapshot()
    except Exception as e:
        notify_dashboard_failure("usage_stats_load", "usage_stats")
        return jsonify({
            "error": "Unable to load Supabase usage stats",
            "detail": str(e),
            "snapshot_table": SUPABASE_USAGE_SNAPSHOT_TABLE,
            "setup_hint": (
                "Apply api_usage_stats_snapshot.sql in Supabase, run "
                "select public.refresh_api_usage_stats_snapshot();, then restart the dashboard."
            ),
        }), 502

    payload = build_usage_snapshot_payload(rows)
    response = make_response(jsonify(payload))
    response.headers["Cache-Control"] = (
        f"private, max-age={USAGE_STATS_CACHE_SECONDS}, "
        f"stale-while-revalidate={USAGE_STATS_CACHE_SECONDS}"
    )
    return response


@app.route('/api/port_data_status', methods=['GET', 'POST'])
def port_data_status():
    if request.method == 'POST':
        return receive_port_monitor_status()
    try:
        return jsonify(load_port_monitor_status())
    except FileNotFoundError:
        return jsonify({
            "error": "Port monitor status file not found",
            "status_path": PORT_MONITOR_STATUS_PATH,
            "setup_hint": "Set PORT_MONITOR_STATUS_PATH to the mounted Major US Port Data Monitor.status.json path.",
            "ports": [],
            "counts": {"ok": 0, "warning": 0, "error": 0, "other": 0},
        }), 404
    except Exception as e:
        return jsonify({
            "error": "Unable to load port monitor status",
            "detail": str(e),
            "status_path": PORT_MONITOR_STATUS_PATH,
            "ports": [],
            "counts": {"ok": 0, "warning": 0, "error": 0, "other": 0},
        }), 502


@app.route('/api/automation_status', methods=['GET', 'POST'])
def automation_status():
    if request.method == 'POST':
        return receive_automation_status()
    try:
        return jsonify(load_automation_statuses())
    except Exception as e:
        return jsonify({
            "error": "Unable to load automation statuses",
            "detail": str(e),
            "automation_status_dir": AUTOMATION_STATUS_DIR,
            "automations": [],
            "counts": {"ok": 0, "warning": 0, "error": 0, "missing": 0, "other": 0},
        }), 502


@app.route('/api/automation_status/<automation_id>')
def automation_status_detail(automation_id):
    payload = load_automation_statuses(include_raw=True)
    for automation in payload.get("automations", []):
        if automation.get("automation_id") == automation_id:
            return jsonify(automation)
    return jsonify({
        "error": "Automation status not found",
        "automation_id": automation_id,
        "setup_hint": "Confirm the automation has posted status JSON or that AUTOMATION_STATUS_PATHS includes its status file.",
    }), 404


def receive_port_monitor_status():
    if not PORT_MONITOR_STATUS_TOKEN:
        return jsonify({
            "error": "Port monitor status posting is not configured",
            "setup_hint": "Set PORT_MONITOR_STATUS_TOKEN in the dashboard environment before accepting posted status updates.",
        }), 503
    provided_token = request.headers.get("X-Port-Monitor-Token", "")
    if provided_token != PORT_MONITOR_STATUS_TOKEN:
        return jsonify({"error": "Invalid port monitor status token"}), 401

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Expected JSON object payload"}), 400
    payload = normalize_port_monitor_status(payload)
    directory = os.path.dirname(PORT_MONITOR_STATUS_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(PORT_MONITOR_STATUS_PATH, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    notify_for_automation_payload(normalize_port_status_as_automation(payload), "port_status")
    return jsonify({
        "status": "saved",
        "status_path": PORT_MONITOR_STATUS_PATH,
        "port_count": len(payload.get("ports", [])),
    })


def receive_automation_status():
    if not AUTOMATION_STATUS_TOKEN:
        return jsonify({
            "error": "Automation status posting is not configured",
            "setup_hint": "Set AUTOMATION_STATUS_TOKEN in the dashboard environment before accepting posted automation updates.",
        }), 503

    provided_token = request.headers.get("Authorization", "")
    expected_token = f"Bearer {AUTOMATION_STATUS_TOKEN}"
    if provided_token != expected_token and request.headers.get("X-Automation-Status-Token", "") != AUTOMATION_STATUS_TOKEN:
        return jsonify({"error": "Invalid automation status token"}), 401

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Expected JSON object payload"}), 400

    automation_id = payload.get("automation_id")
    if not automation_id:
        return jsonify({"error": "automation_id is required"}), 400

    normalized = normalize_automation_status(payload, include_raw=True)
    os.makedirs(AUTOMATION_STATUS_DIR, exist_ok=True)
    status_path = os.path.join(AUTOMATION_STATUS_DIR, f"{safe_status_filename(automation_id)}.json")
    with open(status_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    notify_for_automation_payload(normalized, "automation_status")

    return jsonify({
        "status": "saved",
        "automation_id": automation_id,
        "status_path": status_path,
    })


def load_port_monitor_status():
    if PORT_MONITOR_STATUS_URL:
        request = urllib.request.Request(
            PORT_MONITOR_STATUS_URL,
            headers={"Accept": "application/json", "User-Agent": "ACT-API-Dashboard/1.0"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return normalize_port_monitor_status(json.loads(response.read().decode("utf-8")))
    with open(PORT_MONITOR_STATUS_PATH, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return normalize_port_monitor_status(payload)


def normalize_port_monitor_status(payload):
    payload.setdefault("ports", [])
    payload.setdefault("counts", {"ok": 0, "warning": 0, "error": 0, "other": 0})
    return payload


def load_automation_statuses(include_raw=False):
    statuses = {}
    load_errors = []

    try:
        port_payload = load_port_monitor_status()
        statuses["port_data_monitor"] = normalize_port_status_as_automation(port_payload, include_raw=include_raw)
    except Exception as e:
        load_errors.append({"path": PORT_MONITOR_STATUS_PATH, "error": str(e)})

    for status_path in automation_status_paths():
        try:
            with open(status_path, "r", encoding="utf-8") as handle:
                normalized = normalize_automation_status(json.load(handle), include_raw=include_raw)
                automation_id = normalized.get("automation_id")
                if automation_id:
                    statuses[automation_id] = normalized
        except FileNotFoundError:
            continue
        except Exception as e:
            load_errors.append({"path": status_path, "error": str(e)})

    for expected in EXPECTED_AUTOMATIONS:
        automation_id = expected["automation_id"]
        if automation_id not in statuses:
            statuses[automation_id] = normalize_missing_automation(expected)

    automations = sorted(
        statuses.values(),
        key=lambda item: (status_sort_order(item.get("status")), item.get("automation", "")),
    )
    counts = {"ok": 0, "warning": 0, "error": 0, "missing": 0, "other": 0}
    for item in automations:
        status = item.get("status", "other")
        if status in counts:
            counts[status] += 1
        else:
            counts["other"] += 1

    return {
        "generated_at_utc": dashboard_utc_now(),
        "automation_count": len(automations),
        "counts": counts,
        "load_errors": load_errors,
        "automations": automations,
    }


def automation_status_paths():
    paths = []
    if AUTOMATION_STATUS_DIR:
        paths.extend(glob.glob(os.path.join(AUTOMATION_STATUS_DIR, "*.json")))
    if AUTOMATION_STATUS_PATHS:
        paths.extend(path for path in AUTOMATION_STATUS_PATHS.split(os.pathsep) if path)
    return list(dict.fromkeys(paths))


def normalize_automation_status(payload, include_raw=False):
    automation_id = payload.get("automation_id") or payload.get("id") or "unknown"
    status = normalize_status_value(payload.get("status"))
    failure_count = int(payload.get("failure_count") or 0)
    warning_count = int(payload.get("warning_count") or 0)
    if failure_count > 0:
        status = "error"
    elif warning_count > 0 and status == "ok":
        status = "warning"

    raw_indicators = [
        payload.get("failure_detail"),
        payload.get("warning_detail"),
        payload.get("pending_detail"),
        payload.get("latest_data_period"),
        payload.get("last_success_utc"),
        payload.get("new_rows"),
        payload.get("new_files"),
    ]
    indicators = [str(value) for value in raw_indicators if value not in (None, "")]

    normalized = {
        "automation_id": automation_id,
        "automation": payload.get("automation") or title_from_id(automation_id),
        "cadence": payload.get("cadence") or "unknown",
        "status": status,
        "last_run_utc": payload.get("last_run_utc") or payload.get("finished_utc") or payload.get("generated_at_utc"),
        "next_run_utc": configured_next_run_utc(automation_id),
        "last_success_utc": payload.get("last_success_utc"),
        "latest_data_period": payload.get("latest_data_period"),
        "failure_count": failure_count,
        "failure_detail": payload.get("failure_detail") or "",
        "warning_count": warning_count,
        "warning_detail": payload.get("warning_detail") or "",
        "new_rows": payload.get("new_rows"),
        "new_files": payload.get("new_files"),
        "output_path": payload.get("output_path"),
        "detail_url": payload.get("detail_url") or f"/automations/{automation_id}",
        "control_enabled": automation_control_configured(),
        "indicators": indicators[:3],
        "raw": payload if include_raw else None,
    }
    if not include_raw:
        normalized.pop("raw", None)
    return normalized


def normalize_missing_automation(expected):
    return {
        "automation_id": expected["automation_id"],
        "automation": expected["automation"],
        "cadence": expected.get("cadence", "unknown"),
        "status": "missing",
        "last_run_utc": None,
        "next_run_utc": configured_next_run_utc(expected["automation_id"]),
        "last_success_utc": None,
        "latest_data_period": None,
        "failure_count": 0,
        "failure_detail": "",
        "warning_count": 0,
        "warning_detail": "No status JSON has been received.",
        "new_rows": None,
        "new_files": None,
        "output_path": None,
        "detail_url": expected.get("detail_url") or f"/automations/{expected['automation_id']}",
        "control_enabled": automation_control_configured(),
        "indicators": ["No status JSON has been received."],
    }


def normalize_port_status_as_automation(payload, include_raw=False):
    counts = payload.get("counts", {})
    error_count = int(counts.get("error") or 0)
    warning_count = int(counts.get("warning") or 0)
    if error_count:
        status = "error"
    elif warning_count:
        status = "warning"
    else:
        status = "ok"

    ports = payload.get("ports", [])
    latest_months = [port.get("last_successful_data_month") for port in ports if port.get("last_successful_data_month")]
    last_pulls = [port.get("last_data_pull_utc") for port in ports if port.get("last_data_pull_utc")]
    failure_details = [f"{port.get('port')}: {port.get('failure_detail')}" for port in ports if port.get("failure_detail")]
    latest_period = max(latest_months) if latest_months else None
    last_run = max(last_pulls) if last_pulls else payload.get("generated_at_utc")
    indicators = [
        f"{counts.get('ok', 0)} ports OK",
        f"{warning_count} warnings",
        f"{error_count} failures",
    ]

    normalized = {
        "automation_id": "port_data_monitor",
        "automation": "Major Port Data Monitor",
        "cadence": "daily",
        "status": status,
        "last_run_utc": last_run,
        "next_run_utc": configured_next_run_utc("port_data_monitor"),
        "last_success_utc": last_run if status == "ok" else None,
        "latest_data_period": latest_period,
        "failure_count": error_count,
        "failure_detail": "; ".join(failure_details),
        "warning_count": warning_count,
        "warning_detail": "",
        "new_rows": None,
        "new_files": None,
        "output_path": payload.get("output_path"),
        "detail_url": "/ports",
        "control_enabled": automation_control_configured(),
        "indicators": indicators,
        "raw": payload if include_raw else None,
    }
    if not include_raw:
        normalized.pop("raw", None)
    return normalized


def normalize_status_value(status):
    status = str(status or "unknown").lower()
    if status in {"ok", "success", "healthy"}:
        return "ok"
    if status in {"warning", "partial"}:
        return "warning"
    if status in {"error", "failed", "failure"}:
        return "error"
    if status == "missing":
        return "missing"
    return "other"


def automation_control_configured():
    return bool(AUTOMATION_CONTROL_URL and AUTOMATION_CONTROL_TOKEN and AUTOMATION_OPERATOR_TOKEN)


def status_sort_order(status):
    return {"error": 0, "missing": 1, "warning": 2, "other": 3, "ok": 4}.get(status, 5)


def safe_status_filename(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value)).strip("._") or "unknown"


def title_from_id(value):
    return str(value).replace("_", " ").title()


def dashboard_utc_now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fetch_supabase_usage_snapshot():
    query = urllib.parse.urlencode(
        {
            "select": "dimension,name,call_count,window_start,window_end,refreshed_at",
            "order": "call_count.desc,name.asc",
        }
    )
    snapshot_table = urllib.parse.quote(SUPABASE_USAGE_SNAPSHOT_TABLE.strip("/"), safe="")
    request = urllib.request.Request(
        f"{SUPABASE_URL.rstrip('/')}/rest/v1/{snapshot_table}?{query}",
        headers={
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "Accept": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase REST returned HTTP {e.code}: {body}") from e


def build_usage_snapshot_payload(rows):
    api_name_calls = []
    product_id_calls = []
    refreshed_at = None
    window_start = None
    window_end = None

    for row in rows:
        item = {
            "name": row.get("name"),
            "count": row.get("call_count", 0),
        }

        dimension = row.get("dimension")
        if dimension == "api_name":
            api_name_calls.append(item)
        elif dimension == "product_id":
            product_id_calls.append(item)

        refreshed_at = refreshed_at or row.get("refreshed_at")
        window_start = window_start or row.get("window_start")
        window_end = window_end or row.get("window_end")

    return {
        "api_name_calls": api_name_calls,
        "product_id_calls": product_id_calls,
        "refreshed_at": refreshed_at,
        "window_start": window_start,
        "window_end": window_end,
    }


def inspect_stream_line(upstream_url, event_name, line):
    if not line.startswith(b"data:"):
        return

    component = stream_component_name(upstream_url)
    data = line.decode("utf-8", errors="replace").split(":", 1)[1].strip()
    if not data:
        return

    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        if event_name == "error":
            notify_dashboard_failure("stream_event_error", component)
        return

    if not isinstance(payload, dict):
        return

    process_component_payload(component, payload)


def process_component_payload(component, payload):
    active_failure = update_stream_observability(component, payload)
    reason = classify_stream_failure(component, payload)
    if reason and (component != "ftp_transfer" or active_failure):
        details = stream_failure_details(component, payload)
        if details:
            notify_dashboard_failure(reason, component, details=details)
        else:
            notify_dashboard_failure(reason, component)


FTP_MAILBOX_FAILURES = {"not_authenticated", "connection_failed", "mailbox_poll_failed"}
FTP_TRANSFER_FAILURES = {
    "script_missing", "script_failed", "script_timeout", "transfer_failed",
    "message_move_failed", "error", "failed", "failure",
}


def ftp_failure_kind(status, payload):
    if status in FTP_MAILBOX_FAILURES or (status == "error" and payload.get("message") == "Mailbox poll failed"):
        return "mailbox"
    if status in FTP_TRANSFER_FAILURES:
        return "transfer"
    return None


def classify_stream_failure(component, payload):
    status = str(payload.get("status") or "").lower()

    if component == "api_testing":
        status_code = payload.get("statusCode") or payload.get("status_code") or payload.get("httpStatus") or payload.get("http_status")
        try:
            status_code = int(status_code)
        except (TypeError, ValueError):
            status_code = None
        if payload.get("ok") is True or status_code == 200 or status in {"pass", "ok", "http 200"}:
            return None
        return "api_non_200"

    if component == "folder_monitor" and status in {"worker_health_failed", "error", "failed", "failure"}:
        return "folder_monitor_failure"

    if component == "ftp_transfer":
        kind = ftp_failure_kind(status, payload)
        if kind == "mailbox":
            return "ftp_mailbox_failure"
        if kind == "transfer":
            return "ftp_failure"

    return None


def stream_component_name(upstream_url):
    if upstream_url == API_HEALTH_STREAM_URL:
        return "api_testing"
    if upstream_url == WATCHDOG_STREAM_URL:
        return "folder_monitor"
    if upstream_url == FTP_STREAM_URL:
        return "ftp_transfer"
    return "stream"


def update_stream_observability(component, payload):
    if component not in {"folder_monitor", "ftp_transfer"}:
        return

    now = dashboard_utc_now()
    normalize = normalize_ftp_timestamp if component == "ftp_transfer" else normalize_event_timestamp
    timestamp = normalize(payload.get("timestamp") or payload.get("time") or payload.get("created_at")) or now
    status = str(payload.get("status") or "").lower()
    event = {
        "status": status or "event",
        "message": sanitized_event_message(payload),
        "timestamp": timestamp,
    }

    with STREAM_OBSERVABILITY_LOCK:
        state = STREAM_OBSERVABILITY_STATE.setdefault(component, {"recent_events": []})
        state["last_event_utc"] = timestamp
        state["recent_events"].insert(0, event)
        state["recent_events"] = state["recent_events"][:25]

        if component == "folder_monitor":
            update_folder_monitor_state(state, status, payload, timestamp)
        elif component == "ftp_transfer":
            update_ftp_state(state, status, payload, timestamp)
            kind = ftp_failure_kind(status, payload)
            return bool(kind and active_ftp_error(state, kind))


def update_folder_monitor_state(state, status, payload, timestamp):
    if status in {"monitoring_heartbeat", "monitoring_active", "stream_connected"}:
        state["last_service_heartbeat_utc"] = timestamp
    if status in {"new_file", "modified_file", "ignored", "success", "processed", "uploaded"}:
        state["last_activity_utc"] = timestamp
    if status in {"success", "processed", "uploaded"}:
        state["last_success_utc"] = timestamp
        state["last_success_message"] = sanitized_event_message(payload)
    if status in {"worker_health_failed", "error", "failed", "failure"}:
        state["last_error_utc"] = timestamp
        state["last_error_message"] = sanitized_event_message(payload)
    if status in {"error", "failed", "failure"}:
        state["last_transfer_error_utc"] = timestamp
    if status == "worker_health_ok":
        state["last_worker_health_utc"] = timestamp
        state["worker_health"] = "ok"
    elif status == "worker_health_failed":
        state["last_worker_health_utc"] = timestamp
        state["worker_health"] = "error"


def is_newer_ftp_event(timestamp, previous):
    return not previous or parse_timestamp(timestamp) >= parse_timestamp(previous)


def active_ftp_error(state, kind):
    failure = state.get(f"last_{kind}_error")
    if not failure:
        return None
    success_key = "last_poll_utc" if kind == "mailbox" else "last_transfer_success_utc"
    recovered_at = parse_timestamp(state.get(success_key))
    if not recovered_at or parse_timestamp(failure["timestamp"]) >= recovered_at:
        return failure
    return None


def update_ftp_state(state, status, payload, timestamp):
    if status in {"connected", "stream_connected", "stream_heartbeat"}:
        state["last_service_heartbeat_utc"] = timestamp
    if status in {"authenticated", "not_authenticated"} and is_newer_ftp_event(timestamp, state.get("last_auth_utc")):
        state["last_auth_utc"] = timestamp
        state["authenticated"] = status == "authenticated"
    poll_completed = status in {"poll_completed", "no_matching_messages"}
    transfer_succeeded = status in {
        "script_ran",
        "success",
        "processed",
        "transfer_complete",
        "transfer_success",
        "completed",
    } and payload.get("ok") is not False
    if poll_completed and is_newer_ftp_event(timestamp, state.get("last_poll_utc")):
        state["last_poll_utc"] = timestamp
        state["last_poll_message"] = sanitized_event_message(payload)
        if is_newer_ftp_event(timestamp, state.get("last_auth_utc")):
            state["last_auth_utc"] = timestamp
            state["authenticated"] = True
    if transfer_succeeded and is_newer_ftp_event(timestamp, state.get("last_transfer_success_utc")):
        state["last_transfer_success_utc"] = timestamp
    if (poll_completed or transfer_succeeded) and is_newer_ftp_event(timestamp, state.get("last_success_utc")):
        state["last_success_utc"] = timestamp
        state["last_success_message"] = sanitized_event_message(payload)
    kind = ftp_failure_kind(status, payload)
    if kind:
        error_key = f"last_{kind}_error"
        previous = state.get(error_key) or {}
        if is_newer_ftp_event(timestamp, previous.get("timestamp")):
            state[error_key] = {"timestamp": timestamp, "message": sanitized_event_message(payload)}

    latest_email = extract_ftp_email(payload)
    if latest_email:
        state["latest_email"] = latest_email


def ftp_status_events(probe):
    observed_at = normalize_ftp_timestamp(probe.get("timestamp")) or dashboard_utc_now()
    poll_completed = normalize_ftp_timestamp(probe.get("last_poll_success") or probe.get("last_poll_completed"))
    if poll_completed:
        yield {
            "status": "poll_completed",
            "message": probe.get("last_poll_message") or "Mailbox poll completed",
            "timestamp": poll_completed,
        }

    transfer_success = normalize_ftp_timestamp(probe.get("last_transfer_success"))
    if transfer_success:
        yield {"status": "transfer_success", "message": "Transfer completed", "timestamp": transfer_success}

    authenticated = probe.get("authenticated")
    if isinstance(authenticated, bool):
        yield {
            "status": "authenticated" if authenticated else "not_authenticated",
            "message": "Authenticated" if authenticated else "Mailbox authentication failed",
            "timestamp": observed_at,
        }

    for error_key in ("last_mailbox_error", "last_transfer_error"):
        error = probe.get(error_key)
        if not isinstance(error, dict):
            continue
        status = error.get("status") or "error"
        kind = ftp_failure_kind(status, error)
        if kind is None:
            status = "mailbox_poll_failed" if error_key == "last_mailbox_error" else "error"
            kind = ftp_failure_kind(status, error)
        timestamp = normalize_ftp_timestamp(error.get("timestamp")) or observed_at
        recovery = poll_completed if kind == "mailbox" else transfer_success
        if not recovery or parse_timestamp(timestamp) >= parse_timestamp(recovery):
            yield {"status": status, "message": sanitized_event_message(error), "timestamp": timestamp}


def merge_ftp_status_probe(state, probe):
    if not isinstance(probe, dict):
        return
    ftp_state = state.setdefault("ftp_transfer", {})
    latest_email = extract_ftp_email(probe)
    if latest_email:
        ftp_state["latest_email"] = latest_email
    for event in ftp_status_events(probe):
        update_ftp_state(ftp_state, event["status"], event, event["timestamp"])


def build_work_status_payload():
    with STREAM_OBSERVABILITY_LOCK:
        state = json.loads(json.dumps(STREAM_OBSERVABILITY_STATE))

    ftp_probe = fetch_optional_json(FTP_EMAIL_STATUS_URL, FTP_EMAIL_STATUS_TOKEN) if FTP_EMAIL_STATUS_URL else None
    merge_ftp_status_probe(state, ftp_probe)

    generated_at = dashboard_utc_now()
    return {
        "generated_at_utc": generated_at,
        "stale_after_minutes": WORK_STATUS_STALE_MINUTES,
        "folder_monitor": build_folder_monitor_observability(state.get("folder_monitor", {}), generated_at),
        "ftp_transfer": build_ftp_observability(state.get("ftp_transfer", {}), generated_at),
    }


def build_folder_monitor_observability(state, generated_at):
    ping_ok = fetch_text_status_safely(replace_stream_path(WATCHDOG_STREAM_URL, "ping")) == "pong"
    redis_ok = False
    try:
        redis_ok = fetch_json(replace_stream_path(WATCHDOG_STREAM_URL, "redis-ping")).get("status") == "ok"
    except Exception:
        redis_ok = False

    service_status = "ok" if ping_ok and redis_ok else "warning" if ping_ok else "error"
    work_status, work_reason = classify_work_freshness(
        {**state, "last_error_utc": state.get("last_transfer_error_utc")}, generated_at
    )
    if state.get("worker_health") == "error":
        work_status = "error"
        work_reason = "Worker self-test failed."

    return {
        "service_status": service_status,
        "work_status": work_status,
        "reason": work_reason,
        "ping_ok": ping_ok,
        "redis_ok": redis_ok,
        "last_service_heartbeat_utc": state.get("last_service_heartbeat_utc"),
        "last_worker_health_utc": state.get("last_worker_health_utc"),
        "last_activity_utc": state.get("last_activity_utc"),
        "last_success_utc": state.get("last_success_utc"),
        "last_success_message": state.get("last_success_message"),
        "last_error_utc": state.get("last_error_utc"),
        "last_error_message": state.get("last_error_message"),
        "recent_events": state.get("recent_events", [])[:25],
    }


def build_ftp_observability(state, generated_at):
    service_status = "ok" if summarize_stream_reachability(FTP_STREAM_URL) == "ok" else "error"
    mailbox_error = active_ftp_error(state, "mailbox")
    transfer_error = active_ftp_error(state, "transfer")
    last_error = max(filter(None, (mailbox_error, transfer_error)), key=lambda event: parse_timestamp(event["timestamp"]), default={})
    if state.get("authenticated") is False:
        work_status = "error"
        work_reason = "FTP mailbox authentication failed."
    elif transfer_error:
        work_status = "error"
        work_reason = "Most recent transfer signal is an error."
    elif mailbox_error:
        work_status = "error"
        work_reason = "FTP mailbox poll failed."
    else:
        work_status, work_reason = classify_work_freshness(state, generated_at)

    return {
        "service_status": service_status,
        "work_status": work_status,
        "reason": work_reason,
        "authenticated": state.get("authenticated"),
        "last_auth_utc": state.get("last_auth_utc"),
        "last_service_heartbeat_utc": state.get("last_service_heartbeat_utc"),
        "last_poll_utc": state.get("last_poll_utc"),
        "last_transfer_success_utc": state.get("last_transfer_success_utc"),
        "last_success_utc": state.get("last_success_utc"),
        "last_success_message": state.get("last_success_message"),
        "last_error_utc": last_error.get("timestamp"),
        "last_error_message": last_error.get("message"),
        "latest_email": state.get("latest_email") or {},
        "recent_events": state.get("recent_events", [])[:25],
    }


def classify_work_freshness(state, generated_at):
    last_success = parse_timestamp(state.get("last_success_utc"))
    last_error = parse_timestamp(state.get("last_error_utc"))
    now = parse_timestamp(generated_at)

    if last_error and (not last_success or last_error >= last_success):
        return "error", "Most recent work signal is an error."
    if not last_success:
        return "warning", "No completed work observed yet."
    if now and now.timestamp() - last_success.timestamp() > WORK_STATUS_STALE_MINUTES * 60:
        return "warning", f"No completed work in the last {WORK_STATUS_STALE_MINUTES} minutes."
    return "ok", "Recent completed work observed."


def extract_ftp_email(payload):
    email = first_dict(payload, ("email", "latest_email", "last_email", "message_email")) or payload
    subject = first_value(email, ("subject", "email_subject", "latest_email_subject", "message_subject"))
    received_at = first_value(
        email,
        ("received_at", "received_timestamp", "receivedDateTime", "received_datetime", "email_received_at"),
    )
    sender = first_value(email, ("from", "sender", "sender_email", "from_address", "email_from"))

    if not any([subject, received_at, sender]):
        return None

    return {
        "subject": str(subject) if subject else "",
        "sender": str(sender) if sender else "",
        "received_at": normalize_event_timestamp(received_at) or str(received_at or ""),
    }


def sanitized_event_message(payload):
    message = first_value(payload, ("message", "reason", "status", "event"))
    if isinstance(message, str) and message:
        return truncate_text(message.replace("\n", " "), 180)
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        return truncate_text(" | ".join(str(item) for item in errors[:3]).replace("\n", " "), 180)
    return str(payload.get("status") or "event")


def first_dict(payload, keys):
    for key in keys:
        value = payload.get(key) if isinstance(payload, dict) else None
        if isinstance(value, dict):
            return value
    return None


def first_value(payload, keys):
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = payload.get(key)
        if value not in (None, ""):
            return value
    return None


def truncate_text(value, max_chars):
    value = str(value)
    return value if len(value) <= max_chars else value[: max_chars - 1] + "..."


def normalize_event_timestamp(value):
    parsed = parse_timestamp(value)
    if not parsed:
        return None
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_ftp_timestamp(value):
    parsed = parse_timestamp(value)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if parsed else None


def parse_timestamp(value):
    if not value:
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except Exception:
        return None


def fetch_optional_json(url, token=""):
    try:
        return fetch_json_with_token(url, token)
    except Exception:
        return None


def fetch_json_with_token(url, token=""):
    headers = {"Accept": "application/json", "User-Agent": "ACT-API-Dashboard/1.0"}
    if token:
        headers["X-FTP-Status-Token"] = token
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def monitor_ftp_status_once():
    global FTP_STATUS_MONITOR_FAILURES
    if not FTP_EMAIL_STATUS_URL:
        return None

    try:
        probe = fetch_json_with_token(FTP_EMAIL_STATUS_URL, FTP_EMAIL_STATUS_TOKEN)
    except Exception:
        FTP_STATUS_MONITOR_FAILURES += 1
        if FTP_STATUS_MONITOR_FAILURES >= STREAM_PROXY_ALERT_AFTER_FAILURES:
            notify_dashboard_failure("ftp_status_probe", "ftp_transfer")
        return None

    FTP_STATUS_MONITOR_FAILURES = 0
    if not isinstance(probe, dict):
        return None

    for event in ftp_status_events(probe):
        process_component_payload("ftp_transfer", event)
    return probe


def fetch_text_status_safely(url):
    try:
        return fetch_text_status(url)
    except Exception:
        return ""


def failure_http_status(value):
    if type(value) is int and 400 <= value <= 599:
        return value
    if isinstance(value, str) and re.fullmatch(r"[45][0-9]{2}", value):
        return int(value)
    return None


def describe_http_status(code):
    try:
        return f"HTTP {code} {HTTPStatus(code).phrase}"
    except ValueError:
        return f"HTTP {code}"


def stream_failure_details(component, payload):
    if component == "api_testing":
        code = failure_http_status(first_value(payload, ("statusCode", "status_code", "httpStatus", "http_status")))
        if code:
            return f"An API check returned {describe_http_status(code)}."
    if component == "folder_monitor" and isinstance(payload.get("checks"), dict):
        labels = {"azure": "Azure", "redis": "Redis", "mounts": "source mounts", "observer": "worker threads",
                  "scheduled_folders": "configured folders", "source_scan": "source scans", "transfers": "transfers"}
        failed = [label for check, label in labels.items() if payload["checks"].get(check) == "failed"]
        if failed:
            return f"Failed worker checks include {', '.join(failed)}."
    return None


def notify_for_automation_payload(payload, source):
    status = payload.get("status")
    if status not in {"error", "missing"}:
        return
    component = payload.get("automation_id") or "automation"
    if status == "missing":
        notify_dashboard_failure(f"{source}_missing", component)
        return
    count = payload["failure_count"]
    details = [f"{count} {'failure' if count == 1 else 'failures'} reported."] if count > 0 else []
    raw = payload.get("raw") or {}
    series = raw.get("series_results")
    if component == "freightwaves_sonar" and isinstance(series, list):
        codes = Counter(failure_http_status(row.get("http_status")) for row in series if isinstance(row, dict))
        codes.pop(None, None)
        details.extend(f"{describe_http_status(code)} on {number} of {len(series)} series."
                       for code, number in codes.most_common(3))
    else:
        description = payload.get("failure_detail")
        codes = dict.fromkeys(re.findall(r"\bHTTP(?: Error)? ([45][0-9]{2})\b", description[:2000])) if isinstance(description, str) else {}
        if codes:
            details.append("Reported responses include " + ", ".join(describe_http_status(int(code)) for code in list(codes)[:3]) + ".")
    period = payload.get("latest_data_period")
    if isinstance(period, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", period):
        try:
            details.append(f"Latest stored data is {date.fromisoformat(period).isoformat()}.")
        except ValueError:
            pass
    notify_dashboard_failure(f"{source}_error", component, details=" ".join(details))


def notify_dashboard_failure(reason, component, force=False, details=None):
    if not zoom_notifications_configured():
        return False

    reason = str(reason or "failure")
    component = str(component or "dashboard")
    dedupe_key = f"{component}|{reason}"
    now = time.time()
    last_sent = ZOOM_NOTIFICATION_CACHE.get(dedupe_key)
    if not force and last_sent and now - last_sent < DASHBOARD_ZOOM_DEDUPE_SECONDS:
        return False

    summary = {
        "api_non_200": "An API endpoint check failed.",
        "folder_monitor_failure": "Folder Monitor reported a worker or transfer failure.",
        "ftp_mailbox_failure": "FTP Transfer could not authenticate to or poll its mailbox.",
        "ftp_failure": "FTP Transfer reported an upload or processing failure.",
        "ftp_status_probe": "The dashboard could not read FTP Transfer status.",
        "usage_stats_config": "The dashboard is missing its usage statistics configuration.",
        "usage_stats_load": "The dashboard could not load its usage statistics.",
        "stream_proxy": "The dashboard could not connect to the service's event stream.",
        "stream_event_error": "The dashboard could not process a service event.",
        "automation_status_error": "A scheduled automation reported a failure.",
        "automation_status_missing": "The automation has not reported a status.",
        "port_status_error": "The port monitor reported a source failure.",
        "port_status_missing": "The port monitor has not reported a status.",
    }
    path = next((item.get("detail_url") or f"/automations/{item['automation_id']}"
                 for item in EXPECTED_AUTOMATIONS if item["automation_id"] == component), "/")
    fields = {
        "Alert": "API Dashboard failure",
        "Component": component,
        "Reason": reason,
        "Generated UTC": dashboard_utc_now(),
        "Detail": details or summary.get(reason.removesuffix("_test"), "See the dashboard for the failure status."),
        "Dashboard": DASHBOARD_BASE_URL + path,
    }
    try:
        send_zoom_fields_message(DASHBOARD_ZOOM_WEBHOOK_URL, DASHBOARD_ZOOM_WEBHOOK_TOKEN, fields)
    except Exception:
        return False
    ZOOM_NOTIFICATION_CACHE[dedupe_key] = now
    return True


def zoom_notifications_configured():
    return bool(DASHBOARD_ZOOM_WEBHOOK_URL and DASHBOARD_ZOOM_WEBHOOK_TOKEN)


def send_zoom_fields_message(webhook_url, token, fields):
    request = urllib.request.Request(
        add_query_param(webhook_url, "format", "fields"),
        data=json.dumps(fields, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": token,
            "User-Agent": "ACT-API-Dashboard/1.0 (+zoom alerts)",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read().decode("utf-8", errors="replace")
        if response.status >= 400:
            raise RuntimeError(f"HTTP {response.status}: {body}")


def send_daily_status_digest(force=False):
    if not zoom_notifications_configured():
        return False
    if not force and not DASHBOARD_ZOOM_DAILY_STATUS_ENABLED:
        return False

    fields = build_daily_status_digest_fields()
    try:
        send_zoom_fields_message(DASHBOARD_ZOOM_WEBHOOK_URL, DASHBOARD_ZOOM_WEBHOOK_TOKEN, fields)
    except Exception:
        return False
    return True


def build_daily_status_digest_fields():
    statuses = collect_daily_system_statuses()
    fields = {
        "Alert": "API Dashboard daily status",
        "Generated UTC": dashboard_utc_now(),
        "Schedule": f"Monday-Friday {DASHBOARD_ZOOM_DAILY_STATUS_TIME} {DASHBOARD_ZOOM_DAILY_STATUS_TZ}",
    }
    for key, value in statuses.items():
        fields[key] = value
    return fields


def collect_daily_system_statuses():
    return {
        "API testing": summarize_api_testing_status(),
        "Folder monitor": summarize_folder_monitor_status(),
        "FTP transfer": summarize_ftp_transfer_status(),
        "Usage stats": summarize_usage_stats_status(),
        "Automations": summarize_automation_status(),
        "Port data": summarize_port_data_status(),
    }


def summarize_api_testing_status():
    try:
        payload = fetch_json(api_health_status_url())
        overall = payload.get("overallStatus")
        passing = payload.get("passingEndpointCount")
        total = payload.get("endpointCount") or payload.get("checkedEndpointCount")
        if overall == "pass":
            return f"ok ({passing}/{total} passing)"
        if overall == "pending":
            return "pending"
        failing = payload.get("failingEndpointCount")
        return f"error ({failing} failing)"
    except Exception:
        return "unavailable"


def summarize_folder_monitor_status():
    payload = build_work_status_payload().get("folder_monitor", {})
    return format_component_digest_status(payload)


def summarize_stream_reachability(stream_url):
    try:
        with urllib.request.urlopen(stream_url, timeout=5):
            return "ok"
    except TimeoutError:
        return "ok"
    except Exception:
        return "unavailable"


def summarize_usage_stats_status():
    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        return "missing config"
    try:
        rows = fetch_supabase_usage_snapshot()
        return f"ok ({len(rows)} rows)"
    except Exception:
        return "unavailable"


def summarize_automation_status():
    try:
        payload = load_automation_statuses()
        counts = payload.get("counts", {})
        return (
            f"ok {counts.get('ok', 0)}, "
            f"warning {counts.get('warning', 0)}, "
            f"missing {counts.get('missing', 0)}, "
            f"error {counts.get('error', 0)}"
        )
    except Exception:
        return "unavailable"


def summarize_port_data_status():
    try:
        payload = load_port_monitor_status()
        counts = payload.get("counts", {})
        return f"ok {counts.get('ok', 0)}, warning {counts.get('warning', 0)}, error {counts.get('error', 0)}"
    except Exception:
        return "unavailable"


def summarize_ftp_transfer_status():
    payload = build_work_status_payload().get("ftp_transfer", {})
    return format_component_digest_status(payload)


def format_component_digest_status(payload):
    service_status = payload.get("service_status") or "unknown"
    work_status = payload.get("work_status") or "unknown"
    reason = payload.get("reason") or ""
    return f"service {service_status}, work {work_status}" + (f" ({reason})" if reason else "")


def fetch_json(url):
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ACT-API-Dashboard/1.0"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_text_status(url):
    request = urllib.request.Request(url, headers={"Accept": "text/plain", "User-Agent": "ACT-API-Dashboard/1.0"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read().decode("utf-8", errors="replace").strip()


def api_health_status_url():
    return replace_stream_path(API_HEALTH_STREAM_URL, "healthz")


def replace_stream_path(url, replacement):
    parts = urllib.parse.urlsplit(url)
    path_parts = parts.path.rstrip("/").split("/")
    if path_parts and path_parts[-1] == "stream":
        path_parts[-1] = replacement
    else:
        path_parts.append(replacement)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/".join(path_parts), "", ""))


def maybe_send_scheduled_daily_status(now=None):
    now = now or datetime.now(daily_status_timezone())
    if now.weekday() >= 5:
        return False
    hour, minute = parse_daily_status_time(DASHBOARD_ZOOM_DAILY_STATUS_TIME)
    if (now.hour, now.minute) < (hour, minute):
        return False

    local_date = now.date().isoformat()
    state = read_daily_status_state()
    if state.get("last_sent_local_date") == local_date:
        return False

    if send_daily_status_digest():
        write_daily_status_state({
            "last_sent_local_date": local_date,
            "last_sent_utc": dashboard_utc_now(),
        })
        return True
    return False


def daily_status_scheduler_loop():
    while True:
        maybe_send_scheduled_daily_status()
        time.sleep(60)


def start_daily_status_scheduler():
    global DAILY_STATUS_THREAD_STARTED
    if DAILY_STATUS_THREAD_STARTED or not DASHBOARD_ZOOM_DAILY_STATUS_ENABLED:
        return
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    DAILY_STATUS_THREAD_STARTED = True
    thread = threading.Thread(target=daily_status_scheduler_loop, name="zoom-daily-status", daemon=True)
    thread.start()


def ftp_status_monitor_loop():
    while True:
        monitor_ftp_status_once()
        time.sleep(FTP_STATUS_MONITOR_INTERVAL)


def start_ftp_status_monitor():
    global FTP_STATUS_MONITOR_THREAD_STARTED
    if FTP_STATUS_MONITOR_THREAD_STARTED or not FTP_EMAIL_STATUS_URL:
        return
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    FTP_STATUS_MONITOR_THREAD_STARTED = True
    thread = threading.Thread(target=ftp_status_monitor_loop, name="ftp-status-monitor", daemon=True)
    thread.start()


def daily_status_timezone():
    try:
        return ZoneInfo(DASHBOARD_ZOOM_DAILY_STATUS_TZ)
    except ZoneInfoNotFoundError:
        return timezone.utc


def parse_daily_status_time(value):
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value).strip())
    if not match:
        return 8, 0
    hour = min(max(int(match.group(1)), 0), 23)
    minute = min(max(int(match.group(2)), 0), 59)
    return hour, minute


def read_daily_status_state():
    try:
        with open(DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
            return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def write_daily_status_state(payload):
    directory = os.path.dirname(DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)


def add_query_param(url, name, value):
    parts = urllib.parse.urlsplit(url)
    query_params = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if any(key == name for key, _ in query_params):
        return url
    query_params.append((name, value))
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query_params), parts.fragment)
    )

if __name__ == '__main__':
    start_daily_status_scheduler()
    start_ftp_status_monitor()
    app.run(
        host="0.0.0.0",
        debug=os.getenv("FLASK_DEBUG", "0") == "1",
        threaded=True,
        port=int(os.getenv("APP_PORT", "5005")),
    )
