from __future__ import annotations

from photo_offload.errors import DownloadError


def run_attempts(action, retries: int, sleep, on_retry) -> None:
    """Run `action` until it returns. Sleep between DownloadError failures."""
    if retries < 1:
        raise ValueError("retries must be at least 1")
    last: DownloadError | None = None
    for attempt in range(1, retries + 1):
        try:
            action()
            return
        except DownloadError as exc:
            last = exc
            if attempt == retries or not exc.retryable:
                break
            delay = min(60, 5 * 2 ** (attempt - 1))
            on_retry(attempt, retries, delay, exc)
            sleep(delay)
    assert last is not None
    raise last
