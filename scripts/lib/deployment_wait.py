"""Deployment apply/online synchronization for operator scripts (standard library only)."""
from __future__ import annotations

import time


def wait_for_applied_deployment(*, release: int, fetch, timeout: float = 600, interval: float = 3,
                                sleep=time.sleep, monotonic=time.monotonic) -> dict:
    """Return the existing deployment only after its requested release is applied and stable."""
    deadline = monotonic() + timeout
    while True:
        detail = fetch()
        if detail.get("appliedReleaseNumber") == release and detail.get("operationState") == "stable":
            return detail
        if detail.get("lifecycleState") == "partial_failure" and detail.get("operationState") == "stable":
            raise RuntimeError(
                f"deployment {detail.get('id', '')} apply failed: {detail.get('failureCode') or 'unknown'}")
        if monotonic() >= deadline:
            raise TimeoutError(f"deployment {detail.get('id', '')} apply timed out; inspect operations before retry")
        sleep(interval)
