from datetime import date
from typing import Literal

from pydantic import BaseModel, model_validator

OrderStatus = Literal["pending", "paid", "canceled"]
PaymentStatus = Literal["successful", "canceled", "refunded"]


class HistoryFilters(BaseModel):
    user_id: int | None = None
    from_date: date | None = None
    to_date: date | None = None
    before_id: int | None = None

    @model_validator(mode="after")
    def check_date_range(self) -> "HistoryFilters":
        if self.from_date and self.to_date and self.from_date > self.to_date:
            raise ValueError("from_date must not be later than to_date")
        return self


class OrderFilters(HistoryFilters):
    status: OrderStatus | None = None


class PaymentFilters(HistoryFilters):
    status: PaymentStatus | None = None


class CheckoutRequest(BaseModel):
    total_amount: str
