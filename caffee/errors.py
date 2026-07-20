"""Typed failures. Each drives a different recovery path in the state machine."""


class CaffeeError(Exception):
    pass


class NetworkBlip(CaffeeError):
    """Transport-level hiccup: timeout, connection reset, DNS wobble.

    Retryable against the same handler with backoff.
    """


class PortalChanged(CaffeeError):
    """A handler matched but the portal did not respond as expected.

    Not retryable — the portal's flow has drifted. Dispatch dumps the exchange
    and falls through to the next handler.
    """

    def __init__(self, message: str, *, request=None, response=None):
        super().__init__(message)
        self.request = request
        self.response = response


class LoginRejected(CaffeeError):
    """The portal understood us and said no (quota exhausted, device blocked).

    Retrying immediately will not help.
    """


class WifiError(CaffeeError):
    """An OS-level wifi operation failed."""
