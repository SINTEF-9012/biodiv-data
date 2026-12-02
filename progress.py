"""Progress logging helpers for long-running steps."""

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager


def format_duration(seconds: float) -> str:
    """Format a duration in seconds as a short string.

    Parameters
    ----------
    seconds : float
        Duration in seconds.

    Returns
    -------
    str
        For example ``"12s"``, ``"3m05s"`` or ``"1h02m03s"``.
    """
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{secs:02d}s"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def log_progress(
    logger: logging.Logger, label: str, done: int, total: int, start: float
) -> None:
    """Log items done and time used, remaining and estimated total.

    Remaining time assumes the remaining items take as long, on average, as
    the ones already done.

    Parameters
    ----------
    logger : logging.Logger
        Logger to write to.
    label : str
        Name of the step, used as the message prefix.
    done : int
        Number of items finished so far.
    total : int
        Total number of items.
    start : float
        Start time from ``time.monotonic()``.
    """
    elapsed = time.monotonic() - start
    est_total = elapsed / done * total if done else 0.0
    logger.info(
        "%s: %d/%d done (%d remaining), elapsed %s, remaining ~%s, total ~%s",
        label,
        done,
        total,
        total - done,
        format_duration(elapsed),
        format_duration(est_total - elapsed),
        format_duration(est_total),
    )


@contextmanager
def heartbeat(
    logger: logging.Logger, label: str, interval: float = 30.0
) -> Iterator[None]:
    """Log elapsed time regularly while a blocking call runs.

    Use this around single long calls (GDAL reads, merges, reprojections)
    that give no progress of their own, so remaining time is unknown.

    Parameters
    ----------
    logger : logging.Logger
        Logger to write to.
    label : str
        Name of the step, used as the message prefix.
    interval : float, optional
        Seconds between messages. Default is 30.

    Yields
    ------
    None
    """
    start = time.monotonic()
    stop = threading.Event()

    def run() -> None:
        while not stop.wait(interval):
            elapsed = format_duration(time.monotonic() - start)
            logger.info("%s: still running, elapsed %s", label, elapsed)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    logger.info("%s: started", label)
    try:
        yield
    finally:
        stop.set()
        thread.join()
        elapsed = format_duration(time.monotonic() - start)
        logger.info("%s: ended after %s", label, elapsed)
