"""Checks the values of a dataset against the rules of its fields."""

import math
from collections import Counter
from datetime import date, datetime
from typing import Any, ClassVar

from evenbeam.errors import InvalidInputError

from .field_models import (
    DatasetFields,
    FieldKind,
    FieldMisfit,
    FieldReport,
    FieldRule,
    FieldUse,
    ValueCount,
)

Row = dict[str, Any]


class FieldCheck:
    """A CSV file has only texts, so "12" is a number and "true" a yes."""

    YES_NO: ClassVar[dict[str, bool]] = {"true": True, "false": False}
    SHOWN: ClassVar[int] = 50

    def __init__(self, rules: list[FieldRule]) -> None:
        self._rules = rules

    def report(self, rows: list[Row], saved: bool = True) -> DatasetFields:
        fields, misfits = [], []
        for rule in self._rules:
            wrong = self._wrong(rule, rows)
            misfits += wrong
            fields.append(
                FieldReport(
                    rule=rule,
                    fits=len(rows) - len(wrong),
                    values=self._values(rule, rows),
                )
            )
        misfits.sort(key=lambda misfit: misfit.row)
        return DatasetFields(
            saved=saved,
            rows=len(rows),
            fields=fields,
            misfits=misfits[: self.SHOWN],
        )

    def require(self, rows: list[Row]) -> None:
        """All rows fit, or an error that names the first ones."""
        if problem := self.problem(rows):
            raise problem

    def problem(self, rows: list[Row]) -> InvalidInputError | None:
        misfits = self.report(rows).misfits
        if not misfits:
            return None
        first = misfits[0]
        return InvalidInputError(
            f"row {first.row}, field {first.field}: {first.problem}",
            details=[misfit.model_dump() for misfit in misfits],
        )

    def _wrong(self, rule: FieldRule, rows: list[Row]) -> list[FieldMisfit]:
        wrong, seen = [], {}
        for number, row in enumerate(rows, start=1):
            value = row.get(rule.name)
            problem = self._value(rule, value)
            if problem is None and rule.unique and not self._empty(value):
                first = seen.setdefault(str(value), number)
                if first != number:
                    problem = f"row {first} has the same value"
            if problem:
                wrong.append(FieldMisfit(row=number, field=rule.name, problem=problem))
        return wrong

    def _value(self, rule: FieldRule, value: Any) -> str | None:
        """Why the value does not fit; None: it fits."""
        if self._empty(value):
            return "the value is empty" if rule.required else None
        match rule.kind:
            case FieldKind.TEXT:
                return self._text(rule, value)
            case FieldKind.CHOICE:
                return self._choice(rule, value)
            case FieldKind.NUMBER:
                return self._number(rule, value)
            case FieldKind.BOOLEAN:
                return None if self.yes_no(value) is not None else "not true or false"
            case FieldKind.DATE:
                return None if self.is_date(value) else "not a date like 2026-12-31"
            case FieldKind.JSON:
                return None if isinstance(value, dict | list) else "not JSON"

    @staticmethod
    def _text(rule: FieldRule, value: Any) -> str | None:
        if not isinstance(value, str):
            return "not a text"
        if rule.max_length is not None and len(value) > rule.max_length:
            return f"{len(value)} characters, the most is {rule.max_length}"
        return None

    @staticmethod
    def _choice(rule: FieldRule, value: Any) -> str | None:
        text, allowed = str(value), rule.values
        if not rule.case_sensitive:
            text, allowed = text.casefold(), [one.casefold() for one in allowed]
        return None if text in allowed else f"not one of {', '.join(rule.values)}"

    @classmethod
    def _number(cls, rule: FieldRule, value: Any) -> str | None:
        number = cls.number(value)
        if number is None:
            return "not a number"
        if rule.minimum is not None and number < rule.minimum:
            return f"under {rule.minimum:g}"
        if rule.maximum is not None and number > rule.maximum:
            return f"over {rule.maximum:g}"
        return None

    def _values(self, rule: FieldRule, rows: list[Row]) -> list[ValueCount]:
        if rule.kind not in (FieldKind.CHOICE, FieldKind.BOOLEAN):
            return []
        found = Counter(
            str(value).lower() if isinstance(value, bool) else str(value)
            for row in rows
            if not self._empty(value := row.get(rule.name))
        )
        return [
            ValueCount(value=value, rows=count)
            for value, count in found.most_common(20)
        ]

    # ------------------------------------------------------------- values

    @staticmethod
    def _empty(value: Any) -> bool:
        return value is None or (isinstance(value, str) and not value.strip())

    @classmethod
    def yes_no(cls, value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        return cls.YES_NO.get(value.strip().lower()) if isinstance(value, str) else None

    @staticmethod
    def number(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, int | float | str):
            return None
        try:
            number = float(value)
        except (ValueError, OverflowError):
            return None
        # "nan" and "inf" are numbers only for Python.
        return number if math.isfinite(number) else None

    @staticmethod
    def is_date(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        for read in (date.fromisoformat, datetime.fromisoformat):
            try:
                read(value.strip())
                return len(value.strip()) >= 10
            except ValueError:
                continue
        return False


class FieldGuess:
    """The rules that the rows suggest. Nobody has to write them by hand."""

    # More different values are free text.
    MAX_VALUES: ClassVar[int] = 8
    # A list needs each value about three times, or it is only few rows.
    REPEATS: ClassVar[int] = 3
    ANSWERS: ClassVar[frozenset[str]] = frozenset(
        {"label", "expected", "answer", "expected_output", "reference", "ground_truth"}
    )
    QUESTIONS: ClassVar[frozenset[str]] = frozenset(
        {"question", "input", "text", "query", "message", "prompt"}
    )

    # In a new file a list value of one row, and a hole in a column that is
    # almost full, are more likely mistakes.
    ALMOST_FULL: ClassVar[float] = 0.95

    @classmethod
    def of(cls, rows: list[Row], new_file: bool = False) -> list[FieldRule]:
        """``new_file``: also show what looks like a mistake."""
        names = list(dict.fromkeys(name for row in rows for name in row))
        return [cls._rule(name, rows, new_file) for name in names[:100]]

    @classmethod
    def _rule(cls, name: str, rows: list[Row], new_file: bool) -> FieldRule:
        values = [
            value for row in rows if not FieldCheck._empty(value := row.get(name))
        ]
        full = len(values) == len(rows)
        if new_file:
            full = len(values) >= cls.ALMOST_FULL * len(rows)
        kind = cls._kind(name, values)
        return FieldRule(
            name=name[:200],
            kind=kind,
            use=cls._use(name),
            required=full,
            unique=name == "id",
            values=cls._list(values, new_file) if kind is FieldKind.CHOICE else [],
        )

    @classmethod
    def _list(cls, values: list[Any], new_file: bool) -> list[str]:
        found = Counter(str(value) for value in values)
        often = [value for value, count in found.items() if count > 1]
        return sorted(often if new_file and often else found)

    @classmethod
    def _kind(cls, name: str, values: list[Any]) -> FieldKind:
        if not values or name == "id":
            plain = all(isinstance(value, str) for value in values)
            return FieldKind.TEXT if plain else FieldKind.NUMBER
        if all(FieldCheck.yes_no(value) is not None for value in values):
            return FieldKind.BOOLEAN
        if all(FieldCheck.number(value) is not None for value in values):
            return FieldKind.NUMBER
        if all(FieldCheck.is_date(value) for value in values):
            return FieldKind.DATE
        if all(isinstance(value, dict | list) for value in values):
            return FieldKind.JSON
        if all(isinstance(value, str) for value in values):
            different = len(set(values))
            if (
                different <= cls.MAX_VALUES
                and different * cls.REPEATS <= len(values)
                and max(map(len, values)) <= 60
            ):
                return FieldKind.CHOICE
        return FieldKind.TEXT

    @classmethod
    def _use(cls, name: str) -> FieldUse:
        if name == "id":
            return FieldUse.ROW_NAME
        if name.lower() in cls.ANSWERS:
            return FieldUse.ANSWER
        return FieldUse.QUESTION if name.lower() in cls.QUESTIONS else FieldUse.NONE
