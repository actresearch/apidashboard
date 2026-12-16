# API Monitoring Dashboard

A real-time API monitoring dashboard built with Flask and modern web technologies.

## Features

- **Real-time API Analytics**: Monitor API calls, error rates, and performance metrics
- **Interactive Charts**: Visualize hourly API calls and traffic sources using Chart.js
- **Live Streaming Data**: Real-time updates for API health, watchdog activity, and FTP automations
- **Port Data Status**: Operational view of the major-port data monitor status file
- **Automation Status**: Homepage triage rows and detail pages for recurring data jobs
- **Zoom Workplace Chat Alerts**: Optional low-detail failure notifications for monitored dashboard components
- **Responsive Design**: Modern UI built with Tailwind CSS
- **24-hour and 30-day Analytics**: Comprehensive usage statistics and trends
- **Efficient API Usage Snapshot**: 30-day Supabase usage rankings are read from a small daily aggregate instead of raw log rows

## Dashboard Components

### Summary Cards
- Total API Calls (24h)
- API Error Rate (24h) 
- Average Response Time (24h)
- Hourly Calls Chart (Last 12h)
- Traffic Source Distribution (24h)

### Live Streaming Sections
- **📡 API Health**: Real-time endpoint status monitoring
- **👁 Watchdog Activity**: File system monitoring and heartbeat tracking
- **📤 FTP Automations**: FTP authentication and script execution monitoring

### Analytics
- **📊 API Usage Stats**: Top API consumers over the last 30 days

### Port Data
- **Port Data Status**: One row per tracked port with source status, failure detail, latest successful data month, last pull timestamp, latest TEUs, and source links.

### Automations
- **Automation Summary**: Homepage rows for recurring jobs with status, cadence, last run, latest data, and 1-3 clear indicators.
- **Automation Detail**: `/automations/<automation_id>` displays normalized run details plus raw status JSON for a specific job.
- **Automation Control**: Automation detail pages can open the output file location on the Windows automation machine and manually start an allowed process.

## Technology Stack

- **Backend**: Flask (Python)
- **Frontend**: HTML5, JavaScript (ES6+), Tailwind CSS
- **Charts**: Chart.js
- **Real-time Communication**: Server-Sent Events (SSE)
- **Dependencies**: Flask-SSE, Flask-Cors, Redis

## Installation

1. Clone the repository:
   ```bash
   git clone <repository-url>
   cd API_Dashboard
   ```

2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

3. Run the application:
   ```bash
   python app.py
   ```

4. Open your browser and navigate to `http://localhost:5005`

## Configuration

The dashboard connects to various API endpoints for data:
- API insights: `http://192.168.1.17:5003/api/insights`
- Error monitoring: `http://192.168.1.17:5003/api/error_rate`
- Performance metrics: `http://192.168.1.17:5003/api/performance`
- Traffic analytics: `http://192.168.1.17:5003/api/traffic`

`metrics_service.py` serves these four Application Insights routes from the
separate `api-metrics` container on Server1. It uses the dashboard image and
`metrics-compose.yml`. Its health endpoint is `http://192.168.1.17:5003/health`.
The 24-hour request count and 4xx/5xx error count cover all returned telemetry
records. The response-time average is weighted by records with a duration.
Hourly calls and geographic traffic use that same 60-second cached snapshot.
See [the metrics runbook](METRICS_RUNBOOK.md) for configuration and recovery.
- Usage statistics: local `/api/usage_stats`, backed by Supabase `api_usage_stats_snapshot`
- Port data status: local `/api/port_data_status`, backed by the JSON file from the port monitor
- Automation status: local `/api/automation_status`, backed by posted JSON files in `AUTOMATION_STATUS_DIR`

Update these endpoints in `templates/index.html` to match your API configuration.

### Port data status setup

The port monitor writes `Major US Port Data Monitor.status.json` beside the Excel workbook. The dashboard reads that file from `PORT_MONITOR_STATUS_PATH`; in Docker, the default is:

```bash
PORT_MONITOR_STATUS_PATH=/app/logs/Major US Port Data Monitor.status.json
```

Make the generated JSON visible inside the dashboard container by copying or syncing it into the host directory mounted as `DASHBOARD_LOG_PATH`, or by changing the bind mount and `PORT_MONITOR_STATUS_PATH` to the location where the file is available.

Alternatively, set `PORT_MONITOR_STATUS_URL` to an internal URL that serves the same JSON. When that variable is set, the dashboard reads from the URL instead of the file path.

For a dashboard hosted on a different machine, configure the port monitor to POST status updates to `/api/port_data_status`. Both the Windows port monitor environment and the dashboard container environment must set the same `PORT_MONITOR_STATUS_TOKEN`; do not commit the token.

### Automation status setup

Recurring jobs can POST status JSON to:

```bash
http://<dashboard-host>:5005/api/automation_status
```

The dashboard stores those payloads under:

```bash
AUTOMATION_STATUS_DIR=/app/logs/automations
```

Set the same shared bearer token in the dashboard container and in each Windows automation environment:

```bash
AUTOMATION_STATUS_TOKEN=<shared-status-token>
```

Each automation payload must include `automation_id`. The dashboard currently expects summary rows for:

- `port_data_monitor`
- `aar_weekly_rail`
- `diesel_prices`
- `ata_reports`
- `bts_transborder`
- `freightwaves_sonar`

If an expected automation has not posted a status file yet, the homepage shows it as `missing`. Use `AUTOMATION_STATUS_PATHS` for optional direct file paths when a status JSON is mounted into the container instead of posted.

The Next Run column is calculated from the configured Windows Task Scheduler start times in `app.py`, using America/Indianapolis time. It is a schedule projection, not a live Task Scheduler query; update `AUTOMATION_SCHEDULES` if a task's schedule changes. Daily runs are EIA 05:00, ports 07:00, ATA 08:00, and BTS 08:30. Weekly runs are AAR Thursday 06:00 and FreightWaves Wednesday 07:30.

### Automation control setup

Manual controls require a small helper process on the Windows automation machine because the dashboard container runs on Proxmox and cannot open `C:\...` paths or start local Windows batch files by itself.

On the Windows automation machine:

```cmd
setx AUTOMATION_CONTROL_TOKEN "<shared-control-token>"
cd C:\Users\JOSH\VSCodeProjects\API\API_Dashboard
run_automation_control_agent.bat
```

The helper listens on port `5015` by default and only exposes commands listed in `automation_control_agent.py`.

In the dashboard container or Portainer stack, set:

```bash
AUTOMATION_CONTROL_URL=http://192.168.1.109:5015
AUTOMATION_CONTROL_TOKEN=<same-shared-control-token>
AUTOMATION_OPERATOR_TOKEN=<token-entered-in-dashboard-ui>
```

`AUTOMATION_CONTROL_TOKEN` authenticates the dashboard to the Windows helper. `AUTOMATION_OPERATOR_TOKEN` is entered by a person in the dashboard before either button works, so the LAN page cannot start jobs without that extra token. Keep both values out of git.

### Zoom alert setup

The dashboard sends concise Zoom Workplace Chat alerts for monitored failures. Alerts include the component, time, error summary, and a link to the relevant dashboard view. Where available, the summary includes HTTP status counts, failed health checks, or the latest stored data date. Raw error text, file paths, request URLs, and credentials stay out of the alert.

Configure Zoom's Incoming Webhook Chatbot for the target channel and set these values in the dashboard container or Portainer stack:

```bash
DASHBOARD_ZOOM_WEBHOOK_URL=<zoom-incoming-webhook-endpoint>
DASHBOARD_ZOOM_WEBHOOK_TOKEN=<zoom-verification-token>
DASHBOARD_BASE_URL=http://192.168.1.17:5005
DASHBOARD_ZOOM_DEDUPE_SECONDS=1800
DASHBOARD_ZOOM_DAILY_STATUS_ENABLED=true
DASHBOARD_ZOOM_DAILY_STATUS_TIME=08:00
DASHBOARD_ZOOM_DAILY_STATUS_TZ=America/New_York
```

Initial failure rules:

- `api_testing`: any streamed endpoint without `ok: true`, `statusCode: 200`, `PASS`, or legacy `HTTP 200`.
- `folder_monitor`: `worker_health_failed`, `error`, `failed`, or `failure`.
- `ftp_transfer`: `not_authenticated`, `script_failed`, `error`, `failed`, or `failure`.
- `usage_stats`: missing Supabase config or failure loading the daily usage snapshot.
- posted automation status: normalized `error` or `missing`.
- posted port status: normalized port monitor `error` or `missing`.

Repeated alerts for the same component and reason are deduped for `DASHBOARD_ZOOM_DEDUPE_SECONDS`.

The dashboard also sends a weekday daily status digest at `DASHBOARD_ZOOM_DAILY_STATUS_TIME` in `DASHBOARD_ZOOM_DAILY_STATUS_TZ`. With the default `America/New_York` setting, the alert follows Eastern daylight/standard time changes. The digest includes only component status labels and counts:

- API testing
- Folder monitor
- FTP transfer
- Usage stats
- Automations
- Port data

The daily digest writes its last-sent date to `DASHBOARD_ZOOM_DAILY_STATUS_STATE_PATH` so container restarts do not send duplicate same-day digests.

### FTP and foldermonitor work insight

The dashboard separates service reachability from actual work evidence:

- `Service`: the upstream stream, ping, or Redis check is reachable.
- `Work`: the dashboard has seen a recent completed work event.
- `warning`: the service is reachable, but no completed work has been observed recently.
- `error`: the latest work signal is a failure, authentication failed, or the service is unreachable.

Set `WORK_STATUS_STALE_MINUTES` to control how long a successful FTP/foldermonitor work event remains green. The default is `120`.

FTP can report the most recent email subject, sender, and received timestamp from streamed FTP events when those fields are present. If the FTP service exposes that data from a JSON endpoint, set `FTP_EMAIL_STATUS_URL` and `FTP_EMAIL_STATUS_TOKEN`; the dashboard sends the token as `X-FTP-Status-Token`. Set `FTP_STATUS_MONITOR_INTERVAL` (default `60` seconds) to control the dashboard's independent FTP status check, which preserves real failure alerts even when no dashboard browser is open. Zoom alerts and daily digests still use low-detail component summaries only.

FTP mailbox failures use the Zoom reason `ftp_mailbox_failure`. A newer
successful mailbox read resolves the failure. FTP script and upload failures
use `ftp_failure`; a successful transfer supplies the recovery evidence.
Both reasons have their own notification cooldown. The dashboard can also
recognize a historical mailbox error in the legacy status field during a
rolling deployment. To verify a rollout, check `/api/work_status` for a
fresh poll, then use a labelled failure test against the dashboard notifier
from an isolated process. This avoids writing fake errors to production state.

Reviewed and deployed on 2026-12-04. Server1's dashboard and Portainer stack
54 use [`867fe47`](https://github.com/actresearch/apidashboard/commit/867fe47cf63f163243e5d7a61f09857c83c10d61)
at digest `sha256:0beba0accdd4bde522f5b01b76458935bae10a6cd8d689d8f1c0904749f7d86c`.
The FTP dashboard cleared the closed mailbox incident before the worker
rollout. A synthetic SFTP upload was rejected by a local destination after
rollout. Zoom accepted one labelled `ftp_failure` notification and the
immediate repeat was suppressed. The live dashboard stayed healthy.
Server1 rollback configuration is in
`/home/actserver/api-dashboard-deployments/20261118-237dc47/ftp-alert-recovery-rollback.yml`.

Set `STREAM_PROXY_ALERT_AFTER_FAILURES` to control how many consecutive dashboard stream proxy failures are required before a Zoom failure alert is sent. The default is `3`, which avoids alerting on one quiet or recycled SSE connection.

After deployment, send live test alerts from a trusted machine by posting to the fixed allow-list endpoint with the dashboard operator token:

```bash
curl -X POST http://<dashboard-host>:5005/api/zoom_alert_test/api_testing -H "X-Automation-Operator-Token: <operator-token>"
curl -X POST http://<dashboard-host>:5005/api/zoom_alert_test/folder_monitor -H "X-Automation-Operator-Token: <operator-token>"
curl -X POST http://<dashboard-host>:5005/api/zoom_alert_test/ftp_transfer -H "X-Automation-Operator-Token: <operator-token>"
curl -X POST http://<dashboard-host>:5005/api/zoom_alert_test/usage_stats -H "X-Automation-Operator-Token: <operator-token>"
curl -X POST http://<dashboard-host>:5005/api/zoom_alert_test/port_data_monitor -H "X-Automation-Operator-Token: <operator-token>"
curl -X POST http://<dashboard-host>:5005/api/zoom_alert_test/automation_status -H "X-Automation-Operator-Token: <operator-token>"
```

Send a live daily status digest test:

```bash
curl -X POST http://<dashboard-host>:5005/api/zoom_daily_status_test -H "X-Automation-Operator-Token: <operator-token>"
```

### Supabase usage snapshot setup

The usage rankings should update no more than once per day. Do not point the dashboard at raw `api_request_logs` rows; that causes high Supabase egress as the table grows.

The setup SQL also revokes `anon` and `authenticated` access to raw `api_request_logs` and enables RLS on that table. This protects request metadata while preserving service-role readers and writers. It was applied directly to Supabase project `azxscxcuvvkqzalvsiao` on 2026-09-24; Josh confirmed he owns the project. A zero-row Data API check returned HTTP 401 with the anon key and HTTP 200 with the service-role key; no log rows were fetched. Josh clarified that the Azure Functions serve this separate dashboard, not the customer portal. Their deployed Supabase targets still need confirmation. Keep the service-role key server-side and do not grant raw-log access to browser roles without a reviewed, narrow use case and policy.

1. Apply [api_usage_stats_snapshot.sql](api_usage_stats_snapshot.sql) in the Supabase SQL Editor or your normal migration process.
2. Run the initial refresh:
   ```sql
   select public.refresh_api_usage_stats_snapshot();
   ```
3. Schedule the same refresh once daily. The SQL file includes an optional `pg_cron` snippet for `06:05 UTC`.
4. Configure the dashboard with:
   ```bash
   SUPABASE_URL=https://your-project.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=your-service-role-key
   SUPABASE_USAGE_SNAPSHOT_TABLE=api_usage_stats_snapshot
   USAGE_STATS_CACHE_SECONDS=86400
   ```

## Features Overview

- **Auto-refresh**: Data refreshes every 10 minutes automatically
- **Usage stats caching**: 30-day usage rankings load from the daily Supabase snapshot once per page load
- **Port status page**: `/ports` displays the latest port-monitor status JSON
- **Automation status pages**: `/automations/<automation_id>` displays each recurring job status JSON
- **Manual refresh**: Click the refresh button for immediate updates
- **Responsive design**: Works on desktop and mobile devices
- **Real-time streaming**: Live updates without page refresh
- **Error handling**: Graceful handling of API failures

## License

This project is part of ACT Research's API monitoring infrastructure.
