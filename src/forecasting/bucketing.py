"""Fixed capture-time bucketing with gap-interval compression and late-write rejection."""

from collections import deque
from dataclasses import dataclass
import math
from typing import Any

from src.forecasting.contracts import ClosedBucket, MAX_HISTORY_BUCKETS


@dataclass
class _OpenBucket:
    bucket_index: int
    start_utc: float
    end_utc: float
    start_mono: float
    end_mono: float
    total_count: int = 0
    valid_count: int = 0
    unavailable_count: int = 0
    value_sum: float = 0.0

    def add(self, value: float | None) -> None:
        self.total_count += 1
        if value is not None and math.isfinite(value):
            self.valid_count += 1
            self.value_sum += float(value)
        else:
            self.unavailable_count += 1

    def close(self) -> ClosedBucket:
        valid = self.valid_count > 0
        mean_val = (self.value_sum / self.valid_count) if valid else None
        return ClosedBucket(
            bucket_index=self.bucket_index,
            end_bucket_index=self.bucket_index,
            start_utc=self.start_utc,
            end_utc=self.end_utc,
            start_mono=self.start_mono,
            end_mono=self.end_mono,
            total_count=self.total_count,
            valid_count=self.valid_count,
            unavailable_count=self.unavailable_count,
            value=mean_val,
            is_gap=not valid,
            gap_span=1,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "bucket_index": self.bucket_index,
            "start_utc": round(self.start_utc, 6),
            "end_utc": round(self.end_utc, 6),
            "total_count": self.total_count,
            "valid_count": self.valid_count,
            "unavailable_count": self.unavailable_count,
        }


class SeriesBucketer:
    """Per-series fixed-width capture-time bucketer with O(1) long-downtime compression."""

    def __init__(
        self,
        bucket_seconds: int = 10,
        *,
        max_history: int = MAX_HISTORY_BUCKETS,
    ) -> None:
        if bucket_seconds not in (10, 30, 60):
            raise ValueError("bucket_seconds 必须为 10、30 或 60")
        self.bucket_seconds = int(bucket_seconds)
        self.max_history = int(max_history)
        self.anchor_utc: float | None = None
        self.anchor_mono: float | None = None
        self.open_bucket: _OpenBucket | None = None
        self.history: deque[ClosedBucket] = deque(maxlen=self.max_history)
        self.late_rejected_count = 0

    def reset(self) -> None:
        self.anchor_utc = None
        self.anchor_mono = None
        self.open_bucket = None
        self.history.clear()
        self.late_rejected_count = 0

    def _make_open(self, index: int) -> _OpenBucket:
        assert self.anchor_utc is not None and self.anchor_mono is not None
        delta = float(self.bucket_seconds)
        return _OpenBucket(
            bucket_index=index,
            start_utc=self.anchor_utc + index * delta,
            end_utc=self.anchor_utc + (index + 1) * delta,
            start_mono=self.anchor_mono + index * delta,
            end_mono=self.anchor_mono + (index + 1) * delta,
        )

    def ingest(
        self,
        *,
        captured_utc: float,
        captured_mono: float,
        value: float | None,
    ) -> list[ClosedBucket]:
        """Ingest one frame value by capture time; return any newly closed buckets (O(1))."""
        if not math.isfinite(captured_utc) or not math.isfinite(captured_mono):
            raise ValueError("捕获时间必须为有限数值")
        if self.anchor_mono is None:
            self.anchor_utc = float(captured_utc)
            self.anchor_mono = float(captured_mono)
            self.open_bucket = self._make_open(0)
            self.open_bucket.add(value)
            return []

        assert self.open_bucket is not None and self.anchor_utc is not None
        delta = float(self.bucket_seconds)
        target_index = math.floor((captured_mono - self.anchor_mono) / delta)
        current_index = self.open_bucket.bucket_index

        # Closed buckets never accept late rewrites; earlier capture timestamps are rejected.
        if target_index < current_index:
            self.late_rejected_count += 1
            return []

        if target_index == current_index:
            self.open_bucket.add(value)
            return []

        closed: list[ClosedBucket] = []
        finished = self.open_bucket.close()
        self.history.append(finished)
        closed.append(finished)

        empty_span = target_index - current_index - 1
        if empty_span > 0:
            gap_start_idx = current_index + 1
            gap_end_idx = target_index - 1
            compressed_gap = ClosedBucket(
                bucket_index=gap_start_idx,
                end_bucket_index=gap_end_idx,
                start_utc=self.anchor_utc + gap_start_idx * delta,
                end_utc=self.anchor_utc + target_index * delta,
                start_mono=self.anchor_mono + gap_start_idx * delta,
                end_mono=self.anchor_mono + target_index * delta,
                total_count=0,
                valid_count=0,
                unavailable_count=0,
                value=None,
                is_gap=True,
                gap_span=empty_span,
            )
            self.history.append(compressed_gap)
            closed.append(compressed_gap)

        self.open_bucket = self._make_open(target_index)
        self.open_bucket.add(value)
        return closed

    def flush_open_for_offline(self) -> list[ClosedBucket]:
        """Close the final open bucket at the end of a finite offline backtest stream."""
        if self.open_bucket is None:
            return []
        finished = self.open_bucket.close()
        self.open_bucket = None
        self.history.append(finished)
        return [finished]

    def history_dicts(self) -> list[dict[str, Any]]:
        return [b.to_dict() for b in self.history]

    def open_dict(self) -> dict[str, Any] | None:
        return self.open_bucket.snapshot() if self.open_bucket is not None else None
