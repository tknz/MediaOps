# Monitoring MediaOps

Run one application worker in one replica. Each process starts its own scheduler and keeps job locks in memory. Stop the old process before starting its replacement. Mount the configuration directory as a volume so settings can be replaced atomically.

Use `/healthz` for process liveness. Use `/readyz` for traffic routing. It returns 503 if the scheduler is stopped or the database query fails. Set a short probe timeout at the caller to cover stalled connections. Readiness does not test upstream media services.

## Prometheus and Grafana

1. Set `METRICS_TOKEN` in the application environment to a new random secret, for example the output of `openssl rand -hex 32`. Restart the application. An empty value disables the endpoint (404). A missing or incorrect bearer token returns 401 when enabled.
2. Give Prometheus a read-only file containing the same token. Keep the endpoint on a private network. Use HTTPS across hosts. If using a proxy, forward the Authorization header and suppress credentials, webhook paths and query strings in logs. The supplied container disables Uvicorn access logs.
3. Add the following scrape job to Prometheus. This example assumes Prometheus can resolve the Compose service on the same private network.

```yaml
scrape_configs:
  - job_name: mediaops
    scrape_interval: 30s
    scrape_timeout: 5s
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /run/secrets/mediaops_metrics
    static_configs:
      - targets: ["app:8000"]
```

4. Confirm `up{job="mediaops"} == 1` in Prometheus. In Grafana, import [the dashboard](grafana-mediaops.json) and select your Prometheus data source.

| Gauge | Meaning |
| --- | --- |
| `mediaops_sessions` | Cached Plex sessions including paused streams |
| `mediaops_queue_items` | Cached download rows including Plex background transcodes |
| `mediaops_scheduler_running` | Scheduler running (1) or stopped (0) |
| `mediaops_job_running` | Latest job run is running (1) |
| `mediaops_job_last_success` | Latest finished run completed cleanly (1) or had issues, failed, was skipped or interrupted (0) |
| `mediaops_job_last_duration_seconds` | Runtime of the latest finished run when recorded |
| `mediaops_job_last_finish_timestamp_seconds` | Unix time of the latest finish |

Job series use fixed registry IDs as the only application label. Series appear as records become available. Scrapes read local aggregates and retained run history. No upstream calls are made. The latest finish can be a failure, and a disabled integration can finish without collecting data. Queue rows from failed sources retain their previous timestamps.

For a configured Plex poll running every 30 seconds, alert on `time() - mediaops_job_last_finish_timestamp_seconds{job_id="plex-poll"} > 120` or an absent series after startup. Adjust for your actual schedule. Check `mediaops_job_last_success == 0` separately and inspect **Jobs** for details. A completed audit with findings also sets this gauge to zero.

## Library sources

The dashboard includes active sessions by storage class (`mediaops_sessions_by_storage`) and two byte gauges. `mediaops_stored_bytes` includes local files and DVR recordings. `mediaops_streamed_bytes` reports logical sizes of streamed files. Byte gauges appear after the first Plex inventory with source data. Missing sizes are omitted. Check the inventory status in MediaOps before comparing totals.
