"""The sentences of the messages, in the language of the settings."""

from typing import ClassVar


class MessageTexts:
    """English is the key, as in the pages of the app."""

    TURKISH: ClassVar[dict[str, str]] = {
        "Good morning.": "Günaydın.",
        "{ref} is live and its nightly gate says {verdict}.": (
            "{ref} canlıda ve gece kontrolünün sonucu {verdict}."
        ),
        "{ref} passed its gate and waits for a lead to put it live.": (
            "{ref} gate'i geçti. Canlıya almak için bir lider bekliyor."
        ),
        "{ref} passed its gate and waits for a lead to put it live ({by}).": (
            "{ref} gate'i geçti. Canlıya almak için bir lider bekliyor ({by})."
        ),
        "{ref} is live and was not checked: {reason}": (
            "{ref} canlıda ama kontrol edilemedi: {reason}"
        ),
        "Evenbeam: test message for team {name}": (
            "Evenbeam: {name} takımı için deneme mesajı"
        ),
        "Evenbeam: test message for project {name}": (
            "Evenbeam: {name} projesi için deneme mesajı"
        ),
        "{n} live": "{n} canlı",
        "FAILS: {names}": "KALDI: {names}",
        "not checked: {names}": "kontrol edilmedi: {names}",
        "waits for approval: {names}": "onay bekliyor: {names}",
        "all checked": "hepsi kontrol edildi",
    }

    def __init__(self, language: str) -> None:
        self._texts = self.TURKISH if language == "tr" else {}

    def say(self, text: str, **values: object) -> str:
        return self._texts.get(text, text).format(**values)
