# Dashboard Application Insights metrics

Reviewed on 2026-12-14. ACT Research owns the dashboard. The individual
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
dashboard origin. Save their live values in `/home/actserver/api-metrics-deployments/20261118-237dc47/runtime.env`, owned
by root with mode 600. Keep `/home/actserver/api-metrics-deployments/20261118-237dc47` at mode 700.
`METRICS_IMAGE` pins the released dashboard image by digest. Example variable
names are in `.env.example`.

The input is the Application Insights `requests` table over one explicit rolling
24-hour window. A single query returns hourly endpoint/country/browser
aggregates and caches them in memory for 60 seconds. Counts use `count()` of
telemetry records, consistent with the prior queries. An error is a request
whose `resultCode` starts with 4 or 5. Duration totals and non-null duration
counts produce the response-time average in milliseconds. Azure sampling and
ingestion delay can affect these telemetry measures.

The 24-hour API cards exclude the current and retired gateway availability paths.
Review those observations in Application Insights Availability for test
`actresearchapimanagementconsumption-actresearchapi`. It checks the dedicated
`GET /gateway-health/status` route every five minutes from 16 locations. The
route returns an empty HTTP 200 from APIM and reports gateway reachability. Use
the separate API Testing service to check authenticated report endpoints.

## December 14 operational recovery

- The existing Application Insights ping test targeted the built-in APIM status
  path on a Consumption gateway. The new `gateway-health` API exposes only a
  GET operation with an empty response and no backend. The test retains its
  five-minute interval, 16 locations, and Application Insights association.
  Telemetry showed successful checks on the new route and no further 404s on
  the old path after cutover. The prior test definition is backed up under
  `ACT/GatewayProbeRecovery-20261214` in Josh's local application data.
- Dashboard revision [`81a2c13`](https://github.com/actresearch/apidashboard/commit/81a2c139502c60716db43e71216bc18e25ad50d0)
  runs on Server1 at `sha256:193f2d31eaaa1b7812b3df5963fb6187bdf89a4a56af505f31e922d8a892cc33`.
  A recovered Folder Monitor self-test failure no longer counts as a current
  transfer error. The live dashboard showed healthy service and a warning for
  no completed work observed since the restart. The regression test also
  checks that recovery does not clear a real transfer failure.
- Metrics revision [`f6761be`](https://github.com/actresearch/apidashboard/commit/f6761be30c800fa1a9cd7e4927766e1cd1974170)
  runs at `sha256:5db6af73b69d19c919378fbae55db60beabd6c4ce82a81da56859260d1580c0a`.
  [CI](https://github.com/actresearch/apidashboard/actions/runs/49322027773) passed.
  All four metrics routes returned HTTP 200. For the same 24-hour window an
  independent Azure query matched the dashboard's 43 HTTP errors across 2,951
  non-probe requests. Older probe results remain available in Azure telemetry.
- The two Watchtower services use Docker API 1.40 and distinct scopes
  (`act-dashboard` and `act-apitest`). Portainer stacks 54 and 61 persist these
  settings. Each successfully scanned its own container. The dashboard uses
  a reviewed image digest, while API Testing retains its existing tagged
  workflow. The dashboard, metrics service, API Testing, and both updaters
  passed Docker health checks.
- Protected Server1 deployment and rollback files live in
  `/home/actserver/api-operations-deployments/20261214-dashboard-recovery/{dashboard,metrics,apitest}`.
  Reuse the matching Compose project and environment for each service. To
  roll back a stack, restore its `before-compose.yml` and saved settings in
  Portainer and redeploy the prior reviewed image. For metrics, use the prior
  November release's `metrics-compose.yml` and `runtime.env` together.
  BookStack was signed out and exposed no edit action on the API Dashboard
  page. The GitHub runbook records the verified deployment.

The service returns `/api/insights`, `/api/error_rate`, `/api/performance`, and
`/api/traffic`. These contain aggregate counts, hourly timestamps, endpoint
names, and country/browser groups. The dashboard's 30-day usage lists continue
to use its existing daily snapshot endpoint on port 5005. Upstream query errors
return HTTP 502. The affected dashboard cards show `Unavailable`.

## Build and deploy

1. Run `python -m unittest discover -v`. The GitHub Actions image workflow runs
   these tests before publishing. Confirm the build succeeded and verify the
   image's OCI revision label against the source commit.
2. Back up `/home/actserver/api-metrics-deployments/20261118-237dc47/runtime.env`, the deployment compose file, and the
   prior dashboard image/configuration in a protected directory.
3. Save `metrics-compose.yml` to `/home/actserver/api-metrics-deployments/20261118-237dc47/metrics-compose.yml`, set
   `METRICS_IMAGE` to the reviewed digest in `runtime.env`, and pull that image.
4. Run the deployment command below. The service requires the existing query
   key and has no writable data volume.
5. Deploy the dashboard with the same reviewed image so its cards use full
   error totals, hourly aggregate calls, and the weighted response time.
   Preserve the dashboard's environment and log mount. Save its image pin in
   Portainer's dashboard stack.

Docker is installed as a Snap on Server1. Its compose process could not read
the initial `/opt` deployment location. The release configurations therefore
live in the protected host home directories shown here.

The dashboard release files are in
`/home/actserver/api-dashboard-deployments/20261118-237dc47`. Its deployed compose
uses `env_file: dashboard-runtime.env` to preserve all application values from
the pre-deployment container. Portainer stack 54 also has that root-only file
beside its saved compose. Its older stack variables were incomplete. Retain
this service env file on future redeployments and compare the resulting
container environment with the protected backup. The dashboard log mount is
`/data/api-dashboard/logs:/app/logs`.

```bash
sudo docker compose -p api-metrics \
  --env-file /home/actserver/api-metrics-deployments/20261118-237dc47/runtime.env \
  -f /home/actserver/api-metrics-deployments/20261118-237dc47/metrics-compose.yml up -d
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

For a dashboard image rollback, set its compose image to the prior digest
recorded below and recreate the dashboard with its protected service env file.
Preserve dashboard logs and its other settings. The initial metrics deployment
has no preceding managed-service image. Stop `api-metrics` to remove the new
listener if a rollback requires that, then diagnose the failed query or image.
The initial recovery backup under `/home/actserver/api-metrics-deployments/20261118-237dc47` contains the former source
with its legacy credential and requires root-only access.

## November 18 release evidence

- The deployed source is [`237dc474f116573f0b0961a78a7b014e090da83f`](https://github.com/actresearch/apidashboard/commit/237dc474f116573f0b0961a78a7b014e090da83f).
  Both services use image `ghcr.io/actresearch/apidashboard@sha256:30f593e913380252f120d367c533fe7d06aa1d75c31235472303cafb0d3cbf11`.
- [GitHub Actions run 44374670860](https://github.com/actresearch/apidashboard/actions/runs/44374670860)
  passed 29 tests and published the image. Tests cover full request/error
  totals, weighted duration, hourly aggregation, empty windows, shared caching,
  CORS, and upstream failures.
- An explicit `api-metrics` container restart recovered to healthy, and all
  four metric routes returned HTTP 200 afterward. Host reboot was untested.
- The metrics health endpoint and all four metric routes returned HTTP 200
  with the configured dashboard CORS origin. Docker marked both services healthy.
  A separate Azure query over the identical window reconciled the service's
  counts and average response time. At 1:57 p.m. Eastern, that check returned
  7,636 telemetry requests, 4,613 errors, and about 727.70 milliseconds. Hourly
  and traffic counts each summed to the total. The rolling window changes over
  time and recent Azure ingestion can affect comparisons made sequentially.
- The browser rendered the three metric cards and both charts after reloading
  `http://192.168.1.17:5005/`. Clicking Refresh reloaded call metrics. There were
  no metric-fetch or JavaScript errors after deployment. The existing Tailwind
  CDN production-use warning remained in the console. Mobile layout was untested.
- The prior dashboard image was
  `ghcr.io/actresearch/apidashboard@sha256:090be280a94d720b19646925e0a7bbcb593907beb6885b524a44fe0731059fb9`.
  The first recreation used outdated saved compose mappings and omitted newer
  environment names. These were restored, compared with the active backup,
  and preserved in the service env file used by the saved Portainer compose.
- Restarting the dashboard cleared its in-memory transfer history. FTP status
  reloaded from its configured status endpoint. Folder Monitor's worker health
  passed while its work-history badge awaited a new completed transfer.
- [BookStack's API Dashboard page](http://192.168.1.39/books/act-program-source-catalog/page/api-dashboard)
  was signed out with no edit action on November 18. Wiki publication remains
  pending authenticated access. This GitHub runbook contains the release record.
