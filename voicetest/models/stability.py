from enum import StrEnum

from pydantic import BaseModel


class StabilityVerdict(StrEnum):
    STABLE_PASS = "stable_pass"
    STABLE_FAIL = "stable_fail"
    FLAKY = "flaky"
    PENDING = "pending"
    ERROR = "error"


class MetricStability(BaseModel):
    key: str
    metric: str
    runs: int
    passed: int
    mean: float | None = None
    min: float | None = None
    max: float | None = None
    stddev: float | None = None


class TestStability(BaseModel):
    __test__ = False

    key: str
    name: str
    runs: int
    passed: int
    failed: int
    errored: int
    pending: int
    pass_rate: float | None
    verdict: StabilityVerdict
    metrics: list[MetricStability]
