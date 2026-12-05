from clippiti.services.avsync import AvDriftMonitor


def test_reports_sustained_drift_once_and_recovery() -> None:
  monitor = AvDriftMonitor(threshold_s=0.5, confirm_samples=3)
  # A brief blip (e.g. cache refill) is ignored; missing samples don't reset or count.
  assert [monitor.update(v) for v in (-0.03, 0.9, -0.03, None)] == [None, None, None, None]
  assert [monitor.update(v) for v in (-60.0, -60.1, None, -60.0, -60.2)] == [None, None, None, "drift", None]
  assert monitor.drifting
  assert monitor.update(-0.03) == "recovered"
  assert not monitor.drifting
