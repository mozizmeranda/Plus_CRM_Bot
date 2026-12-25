# config/crm.py
from datetime import date
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator


class StudentCreate(BaseModel):
    full_name: str = Field(..., min_length=1)
    phone: Optional[str] = None
    status: Optional[str] = None
    billing_type: Literal["subscription", "per_session"] = "subscription"
    subscription_start_date: Optional[date] = None
    next_payment_date: Optional[date] = None
    payment_amount: Optional[float] = None
    trainer_id: Optional[int] = None
    calendar_id: Optional[str] = None
    notes: Optional[str] = None
    coach_comment: Optional[str] = None
    skill_level: Optional[str] = None


class StudentUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=1)
    phone: Optional[str] = None
    status: Optional[str] = None
    billing_type: Optional[Literal["subscription", "per_session"]] = None
    subscription_start_date: Optional[date] = None
    next_payment_date: Optional[date] = None
    payment_amount: Optional[float] = None
    trainer_id: Optional[int] = None
    calendar_id: Optional[str] = None
    notes: Optional[str] = None
    coach_comment: Optional[str] = None
    skill_level: Optional[str] = None
    polls_enabled: Optional[bool] = None


class GroupCreate(BaseModel):
    name: str = Field(..., min_length=1)
    trainer_id: Optional[int] = None
    calendar_id: Optional[str] = None
    notes: Optional[str] = None
    student_ids: List[int] = Field(default_factory=list)


class GroupUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1)
    trainer_id: Optional[int] = None
    calendar_id: Optional[str] = None
    notes: Optional[str] = None
    student_ids: Optional[List[int]] = None


class StudentPaymentUpdate(BaseModel):
    payment_made: bool = False
    subscription_start_date: Optional[date] = None
    next_payment_date: Optional[date] = None
    group_id: Optional[int] = None
    amount: Optional[float] = None
    status: Optional[str] = None
    comment: Optional[str] = None
    student_comment: Optional[str] = None
    admin_comment: Optional[str] = None
    payment_method: Optional[Literal["cash", "click", "payme", "transfer", "card"]] = None
    paid_at: Optional[date] = None


class PauseSubscriptionRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class CalendarUserAdminUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    username: Optional[str] = Field(default=None, max_length=255)
    phone: Optional[str] = None
    bio: Optional[str] = None
    photo_url: Optional[str] = None
    is_independent: Optional[bool] = None
    is_trainer: Optional[bool] = None


class VoidPaymentRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500, description="Причина отмены (обязательно)")


class TrainerRentPaymentCreate(BaseModel):
    trainer_id: int
    amount: float
    paid_at: Optional[date] = None
    next_payment_date: Optional[date] = None
    comment: Optional[str] = None
    admin_comment: Optional[str] = None
    payment_method: Optional[Literal["cash", "click", "payme", "transfer", "card"]] = None


class SalaryRateCreate(BaseModel):
    trainer_id: int
    rate_type: Literal["percent", "per_session", "fixed"]
    rate_value: float = Field(..., ge=0)
    effective_from: date
    comment: Optional[str] = None


class SalaryPayoutCreate(BaseModel):
    trainer_id: int
    amount: float = Field(..., gt=0)
    paid_at: Optional[date] = None
    period_from: Optional[date] = None
    period_to: Optional[date] = None
    payment_method: Optional[Literal["cash", "click", "payme", "transfer", "card"]] = None
    comment: Optional[str] = None
    trainer_comment: Optional[str] = None
    admin_comment: Optional[str] = None

    @model_validator(mode="after")
    def validate_period(self) -> "SalaryPayoutCreate":
        if self.period_from and self.period_to and self.period_from > self.period_to:
            raise ValueError("period_from must be <= period_to")
        return self


class ClubExpenseCreate(BaseModel):
    category: Literal["rent", "utilities", "balls", "repair", "other"]
    amount: float = Field(..., gt=0)
    expense_date: Optional[date] = None
    payment_method: Optional[Literal["cash", "click", "payme", "transfer", "card"]] = None
    comment: Optional[str] = None


class RefundCreate(BaseModel):
    amount: float = Field(..., gt=0)
    refund_date: Optional[date] = None
    reason: str = Field(..., min_length=1, max_length=500)
    student_id: Optional[int] = None
    student_payment_id: Optional[int] = None
    booking_id: Optional[str] = None
    payment_method: Optional[Literal["cash", "click", "payme", "transfer", "card"]] = None
    admin_comment: Optional[str] = None


class CalendarMemberUpdate(BaseModel):
    role: Optional[str] = None
    can_edit_schedule: Optional[bool] = None
    employment_type: Optional[str] = None

    @model_validator(mode="after")
    def validate_enums(self) -> "CalendarMemberUpdate":
        if self.role is not None and self.role not in ("admin", "trainer"):
            raise ValueError("role must be 'admin' or 'trainer'")
        if self.employment_type is not None and self.employment_type not in ("club", "rent"):
            raise ValueError("employment_type must be 'club' or 'rent'")
        return self


class PollRuleItem(BaseModel):
    event_hour: int = Field(..., ge=0, le=23)
    send_time: str
    days_before: int = Field(default=0, ge=0, le=1)


class PollRulesUpdate(BaseModel):
    rules: List[PollRuleItem]


class AttendanceUpsert(BaseModel):
    student_id: int
    single_event_id: Optional[int] = None
    recurring_event_id: Optional[int] = None
    event_date: date
    status: str

    @model_validator(mode="after")
    def validate_status(self) -> "AttendanceUpsert":
        if self.status not in ("planned", "confirmed", "declined", "attended", "missed"):
            raise ValueError("Invalid attendance status")
        if not self.single_event_id and not self.recurring_event_id:
            raise ValueError("Either single_event_id or recurring_event_id is required")
        return self


class StudentPanelSettingsUpdate(BaseModel):
    polls_enabled: bool


class StudentPanelAttendanceRequest(BaseModel):
    single_event_id: Optional[int] = None
    recurring_event_id: Optional[int] = None
    event_date: date
    status: str

    @model_validator(mode="after")
    def validate_req(self) -> "StudentPanelAttendanceRequest":
        if self.status not in ("confirmed", "declined"):
            raise ValueError("Student can only set status to 'confirmed' or 'declined'")
        if not self.single_event_id and not self.recurring_event_id:
            raise ValueError("Either single_event_id or recurring_event_id is required")
        return self
