"""The browser and the system of a session, in two words."""

from typing import ClassVar


class Device:
    # The order matters: Edge also says Chrome, and Chrome also says Safari.
    BROWSERS: ClassVar[list[tuple[str, str]]] = [
        ("Edg", "Edge"),
        ("OPR", "Opera"),
        ("Firefox", "Firefox"),
        ("Chrome", "Chrome"),
        ("Safari", "Safari"),
    ]
    SYSTEMS: ClassVar[list[tuple[str, str]]] = [
        ("Android", "Android"),
        ("iPhone", "iPhone"),
        ("iPad", "iPad"),
        ("Windows", "Windows"),
        ("Mac OS", "macOS"),
        ("Linux", "Linux"),
    ]

    @classmethod
    def of(cls, user_agent: str | None) -> str:
        """Only names from the lists: the text of the browser is not kept."""
        text = user_agent or ""
        found = [
            next((name for mark, name in names if mark in text), None)
            for names in (cls.BROWSERS, cls.SYSTEMS)
        ]
        return ", ".join(name for name in found if name)
