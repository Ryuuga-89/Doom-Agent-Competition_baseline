"""壁時計の待機だけを担当する。ゲームticや意思決定間隔は変更しない。"""

import time


class Pacer:
    """Realtimeは試合開始からの絶対期限。遅れたticは待たず、欠落させない。"""

    def __init__(self, mode: str, ticrate: int):
        if mode not in ("fast", "realtime"):
            raise ValueError("unknown pacing mode")
        if type(ticrate) is not int or ticrate != 35:
            raise ValueError("game ticrate must be 35")
        self.mode, self.ticrate = mode, ticrate
        self.started = None
        self.tics = 0
        self.sleep_seconds = 0.
        self.late_tics = 0
        self.max_lag_seconds = 0.
        self.last_lag_seconds = 0.

    def start(self) -> None:
        if self.started is not None:
            raise RuntimeError("Pacer is single-use")
        self.started = time.monotonic()

    def after_tic(self, elapsed_tics: int) -> None:
        if self.started is None:
            raise RuntimeError("Pacer has not started")
        if type(elapsed_tics) is not int or not self.tics <= elapsed_tics <= self.tics + 1:
            raise ValueError("pacing requires consecutive game tics")
        if elapsed_tics == self.tics:
            return  # 進行のない終端通知を遅延ticとして数えない。
        self.tics = elapsed_tics
        if self.mode == "realtime":
            deadline = self.started + elapsed_tics / self.ticrate
            now = time.monotonic()
            if now < deadline:
                time.sleep(deadline - now)
                self.sleep_seconds += time.monotonic() - now
            elif now > deadline:
                self.late_tics += 1
            self.last_lag_seconds = max(0., time.monotonic() - deadline)
            self.max_lag_seconds = max(self.max_lag_seconds, self.last_lag_seconds)

    def snapshot(self) -> dict:
        """起動・RESET・終了通知・cleanupを除く進行区間で集計する。"""
        elapsed = 0. if self.started is None else time.monotonic() - self.started
        return {"mode": self.mode, "ticrate": self.ticrate,
                "overrun_policy": "catch_up_without_skipping",
                "game_tics": self.tics, "elapsed_seconds": elapsed,
                "game_tics_per_second": self.tics / elapsed if elapsed else 0.,
                "sleep_seconds": self.sleep_seconds, "late_tics": self.late_tics,
                "max_lag_seconds": self.max_lag_seconds,
                "last_lag_seconds": self.last_lag_seconds}
