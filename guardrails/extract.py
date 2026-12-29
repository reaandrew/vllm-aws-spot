"""Guardrails AI in an application: read an invoice, check the values, and ask the model again if any check fails."""
import os
import re
from datetime import date
from typing import Literal, Optional

os.environ["OTEL_SDK_DISABLED"] = "true"  # Guardrails AI starts sending traces on import unless told not to.

from guardrails import Guard, settings
from guardrails.validators import FailResult, PassResult, Validator, register_validator
from pydantic import BaseModel, Field

settings.rc.enable_metrics = False


class ImpossibleDate(ValueError):
    """Right format, but no such day. Asking again only pushes the model to invent a date that passes."""


@register_validator(name="vllm/iso-date", data_type="string")
class IsoDate(Validator):
    def validate(self, value, metadata):
        try:
            date.fromisoformat(value)
        except (TypeError, ValueError) as error:
            if re.fullmatch(r"\d{4}-\d\d-\d\d", str(value)):
                raise ImpossibleDate(value) from error
            return FailResult(error_message=f"{value!r} is not a real date in YYYY-MM-DD form.")
        return PassResult()


@register_validator(name="vllm/in-source", data_type=["string", "float"])
class InSource(Validator):
    """The value must appear in the text it was read from. This catches invented names, numbers and totals."""

    def validate(self, value, metadata):
        source = metadata["source"]
        if isinstance(value, str):
            found = bool(value.strip()) and value.lower() in source.lower()
        else:
            # French style puts a space between thousands: 2 340,50.
            source = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", source)
            numbers = re.findall(r"\d[\d.,]*\d|\d", source)
            # 1,250.00 and 318,40 are both common: the last separator followed by two digits is the decimal point.
            plain = {float(re.sub(r"[.,]", "", re.sub(r"[.,](\d{2})$", r"|\1", n)).replace("|", ".")) for n in numbers}
            found = float(value) in plain
        return PassResult() if found else FailResult(error_message=f"{value!r} does not appear in the source text.")


class Invoice(BaseModel):
    supplier: str = Field(json_schema_extra={"validators": [InSource(on_fail="reask")]})
    invoice_number: str = Field(json_schema_extra={"validators": [InSource(on_fail="reask")]})
    date: str = Field(description="YYYY-MM-DD", json_schema_extra={"validators": [IsoDate(on_fail="reask")]})
    currency: Literal["GBP", "EUR", "USD"]
    total: float = Field(json_schema_extra={"validators": [InSource(on_fail="reask")]})
    due_days: Optional[int] = Field(default=None, description="Days until payment is due, or null if not stated")


def extract(text, ask, reasks=2):
    """ask(messages) returns the model's text. Returns (invoice or None, every raw reply in order)."""
    replies = []
    question = {"role": "user", "content": (
        "Extract these fields as JSON: supplier, invoice_number, date (YYYY-MM-DD), currency (GBP, EUR or USD), total "
        "(number), due_days (integer or null). Return only the JSON object.\n\n" + text)}

    def llm(*args, messages, **kwargs):
        if replies:  # The library's follow-up lists the errors but leaves out the invoice, so the model could only guess.
            messages = [question, {"role": "assistant", "content": replies[-1]}, messages[-1]]
        replies.append(ask(messages))
        return replies[-1]

    guard = Guard.for_pydantic(Invoice)
    try:
        result = guard(llm, num_reasks=reasks, metadata={"source": text}, messages=[question])
    except ImpossibleDate:
        return None, replies
    return (result.validated_output if result.validation_passed else None), replies
