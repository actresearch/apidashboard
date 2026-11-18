# Dashboard Application Insights metrics

Reviewed on 2026-11-18. ACT Research owns the dashboard. The individual
operational owner is unconfirmed. Source is the `actresearch/apidashboard`
repository. The release record below identifies the deployed revision.

## Service and data

Server1 (`192.168.1.17`) runs `api-metrics` on host port 5003. The dashboard on
port 5005 reads its aggregate JSON routes. The entry point is
`metrics_service:app`, served by one Gunicorn worker with four threads.
`metrics-compose.yml` uses the same GHCR image as the dashboard. Docker restarts
the service after a process failure or host reboot.

The former entry point `/home/actserver/mounts/azure/app.py` had no registered
system service or container on November 18. Its query credential still worked.
Its local and server copies now read configuration from environment variables.
Rotate the legacy Azure query key and update the protected runtime configuration.

`APP_INSIGHTS_APP_ID` and `APP_INSIGHTS_API_KEY` select and authorize the Azure
Application Insights query. `DASHBOARD_ORIGIN` allows browser reads from the
dashboard origin. Save their live values in `/opt/api-metrics/runtime.env`, owned
by root with mode 600. Keep `/opt/api-metrics` at mode 700.
`METRICS_IMAGE` pins the released dashboard image by digest. Example variable
names are in `.env.example`.

The input is the Application Insights `requests` table over one explicit rolling
24-hour window. A single query returns hourly endpoint/country/browser
aggregates and caches them in memory for 60 seconds. Counts use `count()` of
telemetry records, consistent with the prior queries. An error is a request
whose `resultCode` starts with 4 or 5. Duration totals and non-null duration
counts produce the response-time average in milliseconds. Azure sampling and
ingestion delay can affect these telemetry measures.

The service returns `/api/insights`, `/api/error_rate`, `/api/performance`, and
`/api/traffic`. These contain aggregate counts, hourly timestamps, endpoint
names, and country/browser groups. The dashboard's 30-day usage lists continue
to use its existing daily snapshot endpoint on port 5005. Upstream query errors
return HTTP 502. The affected dashboard cards show `Unavailable`.

## Build and deploy

1. Run `python -m unittest discover -v`. The GitHub Actions image workflow runs
   these tests before publishing. Confirm the build succeeded and verify the
   image's OCI revision label against the source commit.
2. Back up `/opt/api-metrics/runtime.env`, the deployment compose file, and the
   prior dashboard image/configuration in a protected directory.
3. Save `metrics-compose.yml` to `/opt/api-metrics/metrics-compose.yml`, set
   `METRICS_IMAGE` to the reviewed digest in `runtime.env`, and pull that image.
4. Run the deployment command below. The service requires the existing query
   key and has no writable data volume.
5. Deploy the dashboard with the same reviewed image so its cards use full
   error totals, hourly aggregate calls, and the weighted response time.
   Preserve the dashboard's environment and log mount. Save its image pin in
   Portainer's dashboard stack.

```bash
sudo docker compose -p api-metrics \
  --env-file /opt/api-metrics/runtime.env \
  -f /opt/api-metrics/metrics-compose.yml up -d
```

## Health and recovery

Check `http://192.168.1.17:5003/health` and all four metric routes. Docker's health
check exercises the Azure-backed snapshot. Check `docker logs api-metrics` for
low-detail upstream failure types. The browser's Refresh button reloads call
metrics. Reloading the dashboard exercises all four routes and charts.

For a connection refusal, confirm `api-metrics` is running and host port 5003
is published. For a 502, verify the protected credential, the selected Azure
resource, and network access to `api.applicationinsights.io`. Update the runtime
file after rotating the key and recreate the metrics container.

For rollback, set the previous digest in each service's protected environment
and recreate those services. Preserve dashboard logs and its other settings.
The initial recovery backup under `/opt/api-metrics` contains the former source
with its legacy credential and requires root-only access.

## November 18 release evidence

The Azure query succeeded before deployment. Tests cover
request totals, full error totals with more than three failing endpoints,
weighted duration, hourly aggregation, empty windows, shared caching, CORS, and
safe upstream errors. Deployment revision, image digest, actual endpoint results,
and browser verification are recorded here after the rollout.
