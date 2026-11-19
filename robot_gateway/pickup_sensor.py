"""Active-high (idle-low) collection feedback; GPIO is input-only."""
from __future__ import annotations

from dataclasses import dataclass
from threading import Event, Lock, Thread
import time
from typing import Callable


@dataclass(frozen=True)
class InfraredSample:
    level: int | None = None
    captured_at: float = 0.0
    event_sequence: int = 0
    event_at: float = -1.0
    error: str | None = "STARTING"


class InfraredDebouncer:
    def __init__(self, debounce_seconds: float = 0.02) -> None:
        if not 0.005 <= debounce_seconds <= 0.2:
            raise ValueError("infrared debounce must be within [0.005, 0.2] seconds")
        self.debounce_seconds = debounce_seconds
        self.sample = InfraredSample()
        self._raw: int | None = None
        self._since = 0.0
        self._stable: int | None = None

    def feed(self, level: int, now: float) -> InfraredSample:
        if level not in (0, 1):
            raise ValueError("infrared level must be 0 or 1")
        if level != self._raw:
            self._raw, self._since = level, now
        sequence, event_at = self.sample.event_sequence, self.sample.event_at
        if now - self._since + 1e-9 >= self.debounce_seconds and level != self._stable:
            if self._stable == 0 and level == 1:
                sequence += 1
                event_at = self._since  # Reject highs that began before collection.
            self._stable = level
        self.sample = InfraredSample(self._stable, now, sequence, event_at,
                                     None if self._stable is not None else "SETTLING")
        return self.sample


class InfraredReader:
    def __init__(self, pin: int = 4) -> None:
        import lgpio
        self._gpio = lgpio
        self._pin = pin
        self._handle = lgpio.gpiochip_open(0)
        try:
            lgpio.gpio_claim_input(self._handle, pin, lgpio.SET_PULL_DOWN)
        except BaseException:
            self.close()
            raise

    def read(self) -> int:
        return self._gpio.gpio_read(self._handle, self._pin)

    def close(self) -> None:
        if self._handle is not None:
            self._gpio.gpiochip_close(self._handle)
            self._handle = None


class InfraredSampler:
    PERIOD_SECONDS = 0.005

    def __init__(self, pin: int = 4, debounce_seconds: float = 0.02,
                 reader_factory: Callable = InfraredReader,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._pin, self._debounce_seconds = pin, debounce_seconds
        self._reader_factory, self._clock = reader_factory, clock
        self._sample = InfraredSample()
        self._lock, self._stop = Lock(), Event()
        self._thread: Thread | None = None

    def snapshot(self) -> InfraredSample:
        with self._lock:
            return self._sample

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = Thread(target=self._loop, name="tennis-pickup-infrared", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _loop(self) -> None:
        reader = None
        try:
            reader = self._reader_factory(self._pin)
            debounce = InfraredDebouncer(self._debounce_seconds)
            while not self._stop.is_set():
                sample = debounce.feed(reader.read(), self._clock())
                with self._lock:
                    self._sample = sample
                self._stop.wait(self.PERIOD_SECONDS)
        except Exception as exc:
            with self._lock:
                previous = self._sample
                self._sample = InfraredSample(None, self._clock(), previous.event_sequence,
                                              previous.event_at, f"{type(exc).__name__}: {exc}")
        finally:
            if reader is not None:
                reader.close()


class PickupFeedback:
    MAX_SAMPLE_AGE_SECONDS = 0.25
    POST_TRIGGER_SECONDS = 0.75

    def __init__(self, timeout_seconds: float = 5.0) -> None:
        if not 0.5 <= timeout_seconds <= 5.0:
            raise ValueError("pickup feedback timeout must be within [0.5, 5] seconds")
        self.timeout_seconds = timeout_seconds
        self.reset()

    def reset(self) -> None:
        self.started_at: float | None = None
        self.completion_deadline: float | None = None
        self._baseline = 0

    @staticmethod
    def healthy(sample: InfraredSample, now: float) -> bool:
        return (sample.error is None and sample.level in (0, 1)
                and 0 <= now - sample.captured_at <= PickupFeedback.MAX_SAMPLE_AGE_SECONDS)

    def begin(self, sample: InfraredSample, now: float) -> str:
        if not self.healthy(sample, now):
            return "SENSOR_ERROR"
        if sample.level != 0:
            return "SENSOR_BLOCKED"
        self.started_at, self._baseline = now, sample.event_sequence
        return "WAITING"

    def step(self, sample: InfraredSample, now: float) -> str:
        if not self.healthy(sample, now):
            return "SENSOR_ERROR"
        if self.started_at is None:
            return "IDLE"
        # Safety deadline wins over late samples; late feedback is not a success.
        if now >= self.started_at + self.timeout_seconds:
            return "TIMEOUT"
        if self.completion_deadline is not None:
            return "COLLECTED" if now + 1e-9 >= self.completion_deadline else "SETTLING"
        if sample.event_sequence > self._baseline and sample.event_at >= self.started_at:
            self.completion_deadline = now + self.POST_TRIGGER_SECONDS
            return "TRIGGERED"
        return "WAITING"
