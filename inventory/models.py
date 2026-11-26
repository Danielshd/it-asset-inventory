"""Request and response shapes. Pydantic validates every field before it reaches the database."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Category = Literal["laptop", "monitor", "phone", "tablet", "accessory"]
Status = Literal["in_stock", "assigned", "repair", "retired"]

TAG_PATTERN = r"^[A-Z]{2,5}-\d{3,6}$"  # e.g. LT-00123
SERIAL_PATTERN = r"^[A-Za-z0-9-]{4,30}$"
EMAIL_PATTERN = r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$"


class AssetIn(BaseModel):
    asset_tag: str = Field(pattern=TAG_PATTERN, examples=["LT-00123"])
    serial: str = Field(pattern=SERIAL_PATTERN, examples=["C02XK1ABCDEF"])
    model: str = Field(min_length=2, max_length=100, examples=["MacBook Pro 14 M3"])
    category: Category
    purchase_date: date | None = None
    warranty_end: date | None = None
    notes: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def warranty_after_purchase(self):
        if self.purchase_date and self.warranty_end and self.warranty_end < self.purchase_date:
            raise ValueError("warranty_end must be after purchase_date")
        return self


class Asset(AssetIn):
    status: Status
    assigned_to: str | None
    updated_at: str


class AssignIn(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    note: str = Field(default="", max_length=200)


class ReturnIn(BaseModel):
    condition: Literal["ok", "damaged"] = "ok"
    note: str = Field(default="", max_length=200)


class StatusIn(BaseModel):
    status: Literal["in_stock", "repair", "retired"]
    note: str = Field(default="", max_length=200)


class HistoryEntry(BaseModel):
    at: str
    actor: str
    action: str
    detail: str
