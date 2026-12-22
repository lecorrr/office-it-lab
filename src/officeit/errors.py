"""Errors that callers tell apart. Everything the package raises on purpose is an OfficeItError."""


class OfficeItError(Exception):
    pass


class ConfigError(OfficeItError):
    """A company file, a setting or a command argument is wrong."""


class GuardError(OfficeItError):
    """The change was stopped because it is larger than one run may make."""


class RemoteError(OfficeItError):
    """Another system answered with an error, or did not answer."""


class AuthError(RemoteError):
    """The credentials were refused."""


class NotFoundError(RemoteError):
    pass


class ConflictError(RemoteError):
    """The object exists already."""


class RejectedError(RemoteError):
    """The request was understood and refused; sending it again will not help."""


class UnavailableError(RemoteError):
    """Nothing was changed. The request can be sent again."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class OutcomeUnknownError(RemoteError):
    """A write got no answer, so it may have happened. Look before sending it again."""


class BudgetError(OfficeItError):
    """The month's API calls are spent down to the reserve kept for urgent ones."""
