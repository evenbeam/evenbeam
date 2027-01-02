"""What each field of a dataset holds, and which values fit."""

from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, Field, model_validator


class FieldKind(StrEnum):
    TEXT = "text"
    # Only the values of a list.
    CHOICE = "choice"
    NUMBER = "number"
    BOOLEAN = "boolean"
    DATE = "date"
    JSON = "json"


class FieldUse(StrEnum):
    # What the model reads.
    QUESTION = "question"
    # What the answer is compared with.
    ANSWER = "answer"
    # The name of the row.
    ROW_NAME = "row_name"
    NONE = "none"


class FieldRule(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: FieldKind = FieldKind.TEXT
    use: FieldUse = FieldUse.NONE
    # Every row needs a value that is not empty.
    required: bool = False
    # Each value one time.
    unique: bool = False
    # Text: the longest value, in characters.
    max_length: int | None = Field(default=None, ge=1, le=1_000_000)
    # Choice: the values, and whether "Yes" is another value than "yes".
    values: list[str] = Field(default_factory=list, max_length=200)
    case_sensitive: bool = True
    # Number: the lowest and the highest value.
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        if self.kind is FieldKind.CHOICE and not self.values:
            raise ValueError("a list of values needs at least one value")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError("the lowest value is over the highest value")
        return self


class FieldRules(BaseModel):
    """The rules of one dataset. A field without a rule takes every value."""

    rules: list[FieldRule] = Field(max_length=100)

    @model_validator(mode="after")
    def _one_rule_each(self) -> Self:
        names = [rule.name for rule in self.rules]
        if len(set(names)) != len(names):
            raise ValueError("a field has two rules")
        return self


class FieldMisfit(BaseModel):
    """One value that does not fit. ``row`` counts from 1."""

    row: int
    field: str
    problem: str


class ValueCount(BaseModel):
    value: str
    rows: int


class FieldReport(BaseModel):
    """How the rows of one version fit one rule."""

    rule: FieldRule
    fits: int
    # For a list and for yes or no: how often each value comes.
    values: list[ValueCount] = Field(default_factory=list)


class NumberedRow(BaseModel):
    """One row of a file with its number, from 1."""

    row: int
    fields: dict[str, Any]


class RowRepair(BaseModel):
    """New values for a row of a file before it is saved. None: leave the
    row out."""

    row: int = Field(ge=1)
    fields: dict[str, Any] | None


class RowRepairs(BaseModel):
    repairs: list[RowRepair] = Field(max_length=1000)


class DatasetFields(BaseModel):
    # False: nobody saved rules yet; these are found in the rows.
    saved: bool
    rows: int
    fields: list[FieldReport]
    # The first ones only.
    misfits: list[FieldMisfit]
