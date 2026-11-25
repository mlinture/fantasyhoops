from apscheduler.schedulers.background import BackgroundScheduler

from fh.config import load_config
from fh.ingest.scheduler import TZ, add_jobs


def test_jobs_follow_config():
    cfg = load_config()
    cfg["schedule"] = {**cfg["schedule"], "nightly_refresh": "23:00", "poll_minutes": 15}
    sch = BackgroundScheduler(timezone=TZ)
    add_jobs(sch, cfg)
    jobs = {j.id: j for j in sch.get_jobs()}
    assert {"nightly_refresh", "catchup_recompute", "poll", "poll_live", "process_events", "trades_due"} <= set(jobs)
    trig = jobs["nightly_refresh"].trigger
    fields = {f.name: str(f) for f in trig.fields}
    assert fields["hour"] == "23" and fields["minute"] == "0"
    assert jobs["poll"].trigger.interval.total_seconds() == 15 * 60
