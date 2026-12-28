"""In-memory ring buffer for recent log lines used by the debug report."""

import logging
from collections import deque

recent_logs: deque[str] = deque(maxlen=200)


class _BufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            recent_logs.append(self.format(record))
        except (TypeError, ValueError):
            self.handleError(record)


def install() -> None:
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    buffer, console = _BufferHandler(), logging.StreamHandler()
    for handler in (buffer, console):
        handler.setFormatter(formatter)
    logging.getLogger().addHandler(buffer)
    # The app's own messages also go to the container log, from INFO up
    app_log = logging.getLogger("app")
    app_log.setLevel(logging.INFO)
    app_log.addHandler(console)
