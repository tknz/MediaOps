"""Prometheus gauges from local session, queue and job records."""
import json
from datetime import datetime, timezone

from prometheus_client import CollectorRegistry, Gauge, generate_latest
from sqlalchemy import func, select

from ..models import ActiveDownloadItem, ActivePlexSession, LibraryAuditState
from .job_engine import state_key
from .job_registry import JOBS


def snapshot(db, scheduler_running: bool) -> bytes:
    registry = CollectorRegistry()

    def gauge(name, description, labels=()):
        return Gauge('mediaops_' + name, description, labels, registry=registry)

    gauge('scheduler_running', 'Whether the scheduler is running.').set(scheduler_running)
    for model, name, description in (
        (ActivePlexSession, 'sessions', 'Live sessions including paused sessions.'),
        (ActiveDownloadItem, 'queue_items', 'Cached queue items including background transcodes.'),
    ):
        gauge(name, description).set(db.scalar(select(func.count()).select_from(model)))

    by_storage = gauge('sessions_by_storage', 'Active sessions by storage class.', ['storage'])
    counts = dict(db.execute(select(ActivePlexSession.storage, func.count()).group_by(ActivePlexSession.storage)).all())
    for key in ('local', 'dvr', 'streamed', 'unknown'):
        by_storage.labels(key).set(counts.get(key, 0) + (counts.get(None, 0) if key == 'unknown' else 0))
    inventory = db.get(LibraryAuditState, 'inventory-summary')
    if inventory:
        report = json.loads(inventory.payload)
        if 'streamed_bytes' in report:
            gauge('stored_bytes', 'Plex local and DVR file sizes.').set(report['total_bytes'])
            gauge('streamed_bytes', 'Plex streamed file sizes.').set(report['streamed_bytes'])

    running = gauge('job_running', 'Whether the latest run is running.', ['job_id'])
    finished = gauge('job_last_finish_timestamp_seconds', 'Most recent finish in retained history.', ['job_id'])
    success = gauge('job_last_success', 'Whether the last finished run completed without issues.', ['job_id'])
    duration = gauge('job_last_duration_seconds', 'Duration of the last finished run.', ['job_id'])
    keys = {state_key(job.id): job.id for job in JOBS}
    query = select(LibraryAuditState.key, LibraryAuditState.payload).where(LibraryAuditState.key.in_(keys))
    for key, payload in db.execute(query):
        job_id = keys[key]
        runs = json.loads(payload).get('runs', [])
        running.labels(job_id).set(bool(runs and runs[0]['status'] == 'running'))
        last = next((run for run in runs if run.get('finished_at')), None)
        if last:
            stamp = datetime.fromisoformat(last['finished_at']).replace(tzinfo=timezone.utc)
            finished.labels(job_id).set(stamp.timestamp())
            success.labels(job_id).set(last['status'] == 'completed')
            if last.get('duration_seconds') is not None:
                duration.labels(job_id).set(last['duration_seconds'])
    return generate_latest(registry)
