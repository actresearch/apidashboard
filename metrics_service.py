"""Serve aggregate Application Insights metrics for the internal dashboard."""

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request


app = Flask(__name__)
_snapshot = None
_expires_at = 0
_snapshot_lock = threading.Lock()


def query_metrics():
    app_id = os.environ.get("APP_INSIGHTS_APP_ID", "").strip()
    api_key = os.environ.get("APP_INSIGHTS_API_KEY", "").strip()
    if not app_id or not api_key:
        raise ValueError("Application Insights configuration is missing")
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=24)
    query = f"""
        requests
        | where timestamp >= datetime({start.isoformat()}) and timestamp < datetime({end.isoformat()})
        | where name !in ("GET /status-0123456789abcdef", "GET /gateway-health/status")
        | summarize request_count=count(),
            error_count=countif(resultCode startswith "4" or resultCode startswith "5"),
            duration_total=sum(duration), duration_count=countif(isnotnull(duration))
          by name, hour=bin(timestamp, 1h), client_CountryOrRegion, client_Browser
        | order by hour asc
    """
    req = urllib.request.Request(
        f"https://api.applicationinsights.io/v1/apps/{app_id}/query",
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        data = json.load(response)
    if data.get("error") or not data.get("tables"):
        raise ValueError("Application Insights did not return complete metric results")
    table = data["tables"][0]
    columns = [column["name"] for column in table["columns"]]
    required = {"name", "hour", "client_CountryOrRegion", "client_Browser", "request_count",
                "error_count", "duration_total", "duration_count"}
    if not required.issubset(columns):
        raise ValueError("Application Insights metric schema changed")
    return [dict(zip(columns, row)) for row in table["rows"]], start, end


def build_snapshot(rows, start, end):
    endpoints = defaultdict(int)
    errors = defaultdict(int)
    hours = defaultdict(int)
    traffic = defaultdict(int)
    duration_total = 0
    duration_count = 0
    for row in rows:
        count = int(row["request_count"])
        endpoints[row["name"]] += count
        errors[row["name"]] += int(row["error_count"])
        hours[row["hour"]] += count
        traffic[(row["client_CountryOrRegion"] or "Unknown", row["client_Browser"] or "Unknown")] += count
        duration_total += row["duration_total"] or 0
        duration_count += row["duration_count"] or 0
    total = sum(endpoints.values())
    total_errors = sum(errors.values())
    return {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "total_calls": total,
        "total_errors": total_errors,
        "error_rate": f"{total_errors}/{total} ({100 * total_errors / total if total else 0:.2f}%)",
        "endpoints": [{"endpoint": name, "count": count} for name, count in sorted(endpoints.items())],
        "hourly_calls": [{"timestamp": hour, "count": count} for hour, count in sorted(hours.items())],
        "top_error_endpoints": [
            {"endpoint": name, "errors": count}
            for name, count in sorted(errors.items(), key=lambda item: (-item[1], item[0]))[:3] if count
        ],
        "avg_response_time_ms": duration_total / duration_count if duration_count else None,
        "traffic_rows": [[country, browser, count] for (country, browser), count in sorted(traffic.items())],
    }


def get_snapshot():
    global _snapshot, _expires_at
    with _snapshot_lock:
        if _snapshot is None or time.monotonic() >= _expires_at:
            rows, start, end = query_metrics()
            _snapshot = build_snapshot(rows, start, end)
            _expires_at = time.monotonic() + 60
        return _snapshot


@app.after_request
def response_headers(response):
    origin = os.environ.get("DASHBOARD_ORIGIN", "http://192.168.1.17:5005")
    if request.headers.get("Origin") == origin:
        response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Vary"] = "Origin"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(ValueError)
@app.errorhandler(urllib.error.URLError)
@app.errorhandler(TimeoutError)
def metrics_failure(error):
    app.logger.warning("Application Insights metrics unavailable (%s)", type(error).__name__)
    return jsonify(error="Application Insights metrics are temporarily unavailable"), 502


@app.get("/health")
def health():
    snapshot = get_snapshot()
    return jsonify(status="ok", window_end=snapshot["window_end"])


@app.get("/api/insights")
def insights():
    snapshot = get_snapshot()
    return jsonify({key: snapshot[key] for key in ("total_calls", "endpoints", "hourly_calls", "window_start", "window_end")})


@app.get("/api/error_rate")
def error_rate():
    snapshot = get_snapshot()
    return jsonify({key: snapshot[key] for key in ("total_calls", "total_errors", "error_rate", "top_error_endpoints")})


@app.get("/api/performance")
def performance():
    snapshot = get_snapshot()
    average = snapshot["avg_response_time_ms"]
    rows = [["All requests", snapshot["window_end"], average]] if average is not None else []
    return jsonify(avg_response_time_ms=average, tables=[{"rows": rows}])


@app.get("/api/traffic")
def traffic():
    return jsonify(tables=[{"rows": get_snapshot()["traffic_rows"]}])
