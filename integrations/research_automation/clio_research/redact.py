"""Keep the app key out of anything this package logs.

Nothing here is meant to log the key in the first place. This is the last line
of defence for the day something does.
"""

from __future__ import annotations

import logging

REDACTED = "[redacted]"
_LOGGER = logging.getLogger("clio_research")


class Redact(logging.Filter):
    """Takes the secret out of a record's message and out of its traceback.

    It looks for the secret as it is written. A copy in another encoding
    (base64, say) is not recognised.
    """

    def __init__(self, secret: str):
        super().__init__()
        self.secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if self.secret in message:
            record.msg, record.args = message.replace(self.secret, REDACTED), ()
        if record.exc_info:
            # A formatter uses this text when it is already there, so the traceback is scrubbed too.
            text = record.exc_text or logging.Formatter().formatException(record.exc_info)
            record.exc_text = text.replace(self.secret, REDACTED)
        if record.stack_info and self.secret in record.stack_info:
            record.stack_info = record.stack_info.replace(self.secret, REDACTED)
        return True


def guard(secret: str) -> None:
    """From now on, this secret is scrubbed from what the package logs. Safe to call again.

    A filter on a logger sees only what is logged through that very logger, so
    it is also put on every handler the package's logger and the root logger
    have at this moment: that is where lines from child loggers arrive. A
    handler added later is not covered, which is why an orchestrator with its
    own logging is also handed the secret to mask (see ``orchestrate``).
    """
    if not secret:
        return
    for target in (_LOGGER, *_LOGGER.handlers, *logging.getLogger().handlers):
        if not any(isinstance(f, Redact) and f.secret == secret for f in target.filters):
            target.addFilter(Redact(secret))
