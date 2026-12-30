"""Chat calls for a person who waits for the answer."""

from typing import ClassVar

from .patient import PatientChat


class HurriedChat(PatientChat):
    """One more try after a short pause. A gate can wait for a minute, a
    person cannot."""

    ATTEMPTS: ClassVar[int] = 2
    LONGEST_WAIT_S: ClassVar[float] = 5.0
