"""Local monthly voice estimate. No utterances, audio or task data."""

import sqlite3
from datetime import date


def realtime_cost(usage):
    """Realtime 2.1 mini rates in USD per million, December 2026."""
    ins = usage.get("input_token_details") or {}
    outs = usage.get("output_token_details") or {}
    cached = ins.get("cached_tokens_details") or {}
    a, t = ins.get("audio_tokens", 0), ins.get("text_tokens", 0)
    ac, tc = min(a, cached.get("audio_tokens", 0)), min(t, cached.get("text_tokens", 0))
    audio_out = outs.get("audio_tokens", 0)
    other_out = max(outs.get("text_tokens", 0), usage.get("output_tokens", 0) - audio_out)
    return (
        (a - ac) * 10 + ac * 0.30 + (t - tc) * 0.60 + tc * 0.06 + audio_out * 20 + other_out * 2.40
    ) / 1_000_000


class Meter:
    def __init__(self, directory, limit):
        self.limit = limit
        self.db = sqlite3.connect(directory / "usage.sqlite3", timeout=1)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS totals "
            "(month TEXT PRIMARY KEY, realtime REAL, characters INTEGER)"
        )
        self.record()

    def record(self, *, usage=None, characters=0):
        self.month = date.today().strftime("%Y-%m")
        with self.db:
            self.db.execute(
                "INSERT INTO totals VALUES (?, ?, ?) ON CONFLICT(month) DO UPDATE SET "
                "realtime=realtime+excluded.realtime, characters=characters+excluded.characters",
                (self.month, realtime_cost(usage or {}), characters),
            )
            rt, chars = self.db.execute(
                "SELECT realtime, characters FROM totals WHERE month=?", (self.month,)
            ).fetchone()
        self.total = rt + chars * 0.04 / 1000

    def allowed(self, characters=0):
        if self.month != date.today().strftime("%Y-%m"):
            self.record()
        return self.total + characters * 0.04 / 1000 < self.limit

    def close(self):
        self.db.close()
