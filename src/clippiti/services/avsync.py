"""Detects sustained audio/video desync in the live player."""


class AvDriftMonitor:
  """Turns periodic A/V offset samples into drift/recovery events.

  The offset (audio position minus video position, in seconds) must exceed
  ``threshold_s`` for ``confirm_samples`` consecutive samples before a drift is
  reported, so brief blips such as a cache refill don't count. Recovery is
  reported on the first sample back under the threshold.
  """

  def __init__(self, threshold_s: float = 0.5, confirm_samples: int = 3) -> None:
    self._threshold_s = threshold_s
    self._confirm_samples = max(1, confirm_samples)
    self._over_count = 0
    self.drifting = False

  def update(self, offset_s: float | None) -> str | None:
    """Feed one sample; returns "drift", "recovered", or None."""
    if offset_s is None:
      return None
    over = abs(offset_s) > self._threshold_s
    self._over_count = self._over_count + 1 if over else 0
    if not self.drifting and self._over_count >= self._confirm_samples:
      self.drifting = True
      return "drift"
    if self.drifting and not over:
      self.drifting = False
      return "recovered"
    return None
