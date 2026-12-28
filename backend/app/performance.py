from time import perf_counter
from functools import wraps
from inspect import iscoroutinefunction
from prometheus_client import Histogram

DETECTOR_DURATION = Histogram(name="mai_detector_duration_seconds", documentation="Detector execution duration in seconds",
                              labelnames=["detector"], buckets=(
    0.00001,
    0.00005,
    0.0001,
    0.0005,
    0.001,
    0.005,
    0.01,
    0.05,
    0.1,
    0.5,
    1.0,
    5.0,
))


def measure_detector(func):
    detector_name = func.__qualname__.split(".")[0]
    # Separate asynchronous classification (including model latency) from local checks.
    if func.__name__ == "classify":
        detector_name += ".classify"
    histogram = DETECTOR_DURATION.labels(detector=detector_name)

    if iscoroutinefunction(func):

        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            start = perf_counter()

            try:
                return await func(*args, **kwargs)
            finally:
                duration = perf_counter() - start
                histogram.observe(duration)

        return async_wrapper

    @wraps(func)
    def wrapper(*args, **kwargs):
        start = perf_counter()

        try:
            return func(*args, **kwargs)
        finally:
            duration = perf_counter() - start
            histogram.observe(duration)

    return wrapper