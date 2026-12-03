from datetime import date
from typing import Literal

from pydantic import BaseModel

OrderStatus = Literal["pending", "paid", "canceled"]
PaymentStatus = Literal["successful", "canceled", "refunded"]


class HistoryFilters(BaseModel):
    user_id: int | None = None
    from_date: date | None = None
    to_date: date | None = None
    before_id: int | None = None


class OrderFilters(HistoryFilters):
    status: OrderStatus | None = None


class PaymentFilters(HistoryFilters):
    status: PaymentStatus | None = None


class CheckoutRequest(BaseModel):
    total_amount: str
