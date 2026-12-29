"""AIMD backpressure for the NAT worker loop.

Pure logic, no I/O: multiplicative increase on transient NAT failures,
additive decrease on clean cycles, bounded by [base, ceiling].
"""

from dataclasses import dataclass, field

_INCREASE_FACTOR = 2.0


@dataclass
class BackoffController:
    base_seconds: float
    ceiling_seconds: float
    current_seconds: float = field(init=False)

    def __post_init__(self) -> None:
        if self.base_seconds <= 0:
            raise ValueError('base_seconds must be positive')
        if self.ceiling_seconds < self.base_seconds:
            raise ValueError('ceiling_seconds must be >= base_seconds')
        self.current_seconds = self.base_seconds

    def on_cycle(self, transient_errors: int) -> float:
        if transient_errors > 0:
            self.current_seconds = min(
                self.current_seconds * _INCREASE_FACTOR,
                self.ceiling_seconds,
            )
        else:
            self.current_seconds = max(
                self.base_seconds,
                self.current_seconds - self.base_seconds,
            )
        return self.current_seconds
