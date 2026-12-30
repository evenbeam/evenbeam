"""Two people who change the same thing at the same time."""

from .errors import ConflictError


class SaveOrder:
    """The page sends the newest version that it knew when the change began.
    A save on top of a newer one would hide the work of another person."""

    @staticmethod
    def check(latest: int, known: int | None) -> None:
        """``known`` None: the caller does not look at versions (an API key
        that uploads a file each night)."""
        if known is not None and latest > known:
            raise ConflictError(
                f"somebody saved version {latest} while you worked on version"
                f" {known}. Look at it, then save again"
            )
