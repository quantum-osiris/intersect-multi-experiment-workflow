"""Edge-to-Cloud Streaming Telemetry Compression, Deadband Filtering & QoS Backpressure (Sprint 7).

Implements:
- QoSPriority: Traffic classification ensuring CRITICAL_SAFETY and HIGH_CONTROL
  messages never drop under edge-to-cloud bandwidth backpressure.
- WindowAggregateStats: Sliding-window min, max, mean, std, and p95 quantile metrics.
- AdaptiveTelemetryStreamProcessor: Performs delta/deadband filtering on high-rate
  sensor streams, enforces token-bucket QoS backpressure, and attaches to an
  IntersectEventBus for live telemetry aggregation.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Deque, Dict, List, Optional

from .microservices import IntersectEventBus, IntersectMessage, MessageKind


class QoSPriority(str, Enum):
    """Edge-to-cloud streaming Quality-of-Service traffic priority classes."""

    CRITICAL_SAFETY = "CRITICAL_SAFETY"
    HIGH_CONTROL = "HIGH_CONTROL"
    NORMAL_TELEMETRY = "NORMAL_TELEMETRY"
    BULK_DIAGNOSTIC = "BULK_DIAGNOSTIC"


@dataclass
class WindowAggregateStats:
    """Sliding-window statistical summary for a sensor metric stream."""

    metric_key: str
    count: int
    min_val: float
    max_val: float
    mean_val: float
    std_val: float
    p95_val: float
    last_val: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metric_key": self.metric_key,
            "count": self.count,
            "min": round(self.min_val, 4),
            "max": round(self.max_val, 4),
            "mean": round(self.mean_val, 4),
            "std": round(self.std_val, 4),
            "p95": round(self.p95_val, 4),
            "last": round(self.last_val, 4),
        }


class AdaptiveTelemetryStreamProcessor:
    """High-throughput edge telemetry processor with deadband compression and QoS backpressure."""

    def __init__(
        self,
        default_deadband: float = 0.05,
        window_size: int = 128,
        max_tokens: int = 500,
    ) -> None:
        self.default_deadband = max(0.0, default_deadband)
        self.window_size = max(4, window_size)
        self.max_tokens = max(1, max_tokens)
        self.available_tokens: int = self.max_tokens

        self.deadbands_by_metric: Dict[str, float] = {}
        self._last_transmitted_by_key: Dict[str, float] = {}
        self._windows_by_key: Dict[str, Deque[float]] = {}

        self.raw_samples_ingested: int = 0
        self.deadband_suppressed_samples: int = 0
        self.qos_dropped_samples: int = 0
        self.transmitted_samples: int = 0
        self.transmitted_by_qos: Dict[str, int] = {
            q.value: 0 for q in QoSPriority
        }
        self.dropped_by_qos: Dict[str, int] = {
            q.value: 0 for q in QoSPriority
        }
        self._unsubscribe_fn: Optional[Callable[[], None]] = None

    def set_deadband(self, metric_key: str, deadband: float) -> None:
        self.deadbands_by_metric[metric_key] = max(0.0, float(deadband))

    def refill_tokens(self, tokens: Optional[int] = None) -> None:
        self.available_tokens = min(
            self.max_tokens,
            self.available_tokens + (tokens if tokens is not None else self.max_tokens),
        )

    def ingest_sample(
        self,
        source_id: str,
        metric: str,
        value: float,
        qos: QoSPriority = QoSPriority.NORMAL_TELEMETRY,
    ) -> bool:
        """Ingest a telemetry sample; return True if transmitted, False if suppressed/dropped."""
        key = f"{source_id}.{metric}"
        val = float(value)
        self.raw_samples_ingested += 1

        # Always record into the local edge ring buffer for sliding-window analytics
        win = self._windows_by_key.get(key)
        if win is None:
            win = deque(maxlen=self.window_size)
            self._windows_by_key[key] = win
        win.append(val)

        # 1. CRITICAL_SAFETY and HIGH_CONTROL bypass deadband & token exhaustion (zero drops!)
        if qos in (QoSPriority.CRITICAL_SAFETY, QoSPriority.HIGH_CONTROL):
            self._last_transmitted_by_key[key] = val
            self.transmitted_samples += 1
            self.transmitted_by_qos[qos.value] += 1
            if self.available_tokens > 0:
                self.available_tokens -= 1
            return True

        # 2. Deadband / delta compression check
        deadband = self.deadbands_by_metric.get(key, self.default_deadband)
        if key in self._last_transmitted_by_key:
            delta = abs(val - self._last_transmitted_by_key[key])
            if delta < deadband:
                self.deadband_suppressed_samples += 1
                return False

        # 3. Token-bucket backpressure check for NORMAL_TELEMETRY / BULK_DIAGNOSTIC
        if self.available_tokens <= 0:
            self.qos_dropped_samples += 1
            self.dropped_by_qos[qos.value] += 1
            return False

        self.available_tokens -= 1
        self._last_transmitted_by_key[key] = val
        self.transmitted_samples += 1
        self.transmitted_by_qos[qos.value] += 1
        return True

    def attach_to_event_bus(self, bus: IntersectEventBus) -> None:
        """Subscribe to all messages on IntersectEventBus and process telemetry/safety traffic."""
        if self._unsubscribe_fn is not None:
            return

        async def _on_message(msg: IntersectMessage) -> None:
            if msg.kind == MessageKind.SAFETY_ALERT:
                self.ingest_sample(
                    source_id=msg.sender_id,
                    metric="safety_alert",
                    value=1.0,
                    qos=QoSPriority.CRITICAL_SAFETY,
                )
            elif msg.kind in (MessageKind.COMMAND_REQUEST, MessageKind.COMMAND_REPLY):
                self.ingest_sample(
                    source_id=msg.sender_id,
                    metric="control_rpc",
                    value=1.0,
                    qos=QoSPriority.HIGH_CONTROL,
                )
            elif msg.kind == MessageKind.TELEMETRY_EVENT:
                src = str(msg.payload.get("source_id", msg.sender_id))
                met = str(msg.payload.get("metric", "value"))
                val = float(msg.payload.get("value", 0.0))
                self.ingest_sample(
                    source_id=src,
                    metric=met,
                    value=val,
                    qos=QoSPriority.NORMAL_TELEMETRY,
                )

        self._unsubscribe_fn = bus.subscribe("*", _on_message)

    def compute_window_stats(self, metric_key: str) -> Optional[WindowAggregateStats]:
        win = self._windows_by_key.get(metric_key)
        if not win:
            return None
        vals = list(win)
        n = len(vals)
        mean = sum(vals) / n
        variance = sum((x - mean) ** 2 for x in vals) / n
        sorted_vals = sorted(vals)
        p95_idx = min(n - 1, int(math.ceil(0.95 * n)) - 1)
        return WindowAggregateStats(
            metric_key=metric_key,
            count=n,
            min_val=sorted_vals[0],
            max_val=sorted_vals[-1],
            mean_val=mean,
            std_val=math.sqrt(variance),
            p95_val=sorted_vals[max(0, p95_idx)],
            last_val=vals[-1],
        )

    def summary(self) -> Dict[str, Any]:
        ratio = (
            round(self.raw_samples_ingested / max(1, self.transmitted_samples), 3)
            if self.raw_samples_ingested > 0
            else 1.0
        )
        return {
            "raw_samples_ingested": self.raw_samples_ingested,
            "transmitted_samples": self.transmitted_samples,
            "deadband_suppressed_samples": self.deadband_suppressed_samples,
            "qos_dropped_samples": self.qos_dropped_samples,
            "compression_ratio": ratio,
            "available_tokens": self.available_tokens,
            "transmitted_by_qos": dict(self.transmitted_by_qos),
            "dropped_by_qos": dict(self.dropped_by_qos),
            "window_aggregates": {
                k: self.compute_window_stats(k).to_dict()  # type: ignore[union-attr]
                for k in sorted(self._windows_by_key.keys())
                if self.compute_window_stats(k) is not None
            },
        }
