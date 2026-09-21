class PhotoOffloadError(Exception):
    """Base error for problems the command should explain and stop on."""


class UserError(PhotoOffloadError):
    """The command cannot proceed with the album, folder, or permissions given."""


class DownloadError(PhotoOffloadError):
    """One original could not be fetched. The run can continue with the next one."""

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class AuthorizationError(UserError):
    """Photos declined to give this program the library."""
