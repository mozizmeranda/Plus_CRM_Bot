# config/crm.py
from datetime import date
from typing import Dict, List, Optional
from pydantic import BaseModel, Field, model_validator


class StudentCreate(BaseModel):
    full_name: str = Field(..., min_length=1)
    phone: Optional[str] = None
    status: Optional[str] = None
    next_payment_date: Optional[date] = None
    payment_amount: Optional[float] = None
    trainer_id: Optional[int] = None
    calendar_id: Optional[str] = None
    notes: Optional[str] = None
    coach_comment: Optional[str] = None
    skill_level: Optional[str] = None
    skills_json: Optional[Dict[str, Optional[int]]] = None


class StudentUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=1)
    phone: Optional[str] = None
    status: Optional[str] = None
    next_payment_date: Optional[date] = None
    payment_amount: Optional[float] = None
    trainer_id: Optional[int] = None
    calendar_id: Optional[str] = None
    notes: Optional[str] = None
    coach_comment: Optional[str] = None
    skill_level: Optional[str] = None
    skills_json: Optional[Dict[str, Optional[int]]] = None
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
    next_payment_date: Optional[date] = None
    amount: Optional[float] = None
    status: Optional[str] = None
    comment: Optional[str] = None
    paid_at: Optional[date] = None


class TrainerRentPaymentCreate(BaseModel):
    trainer_id: int
    amount: float
    paid_at: Optional[date] = None
    next_payment_date: Optional[date] = None
    comment: Optional[str] = None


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


class SkillRatingItem(BaseModel):
    skill_key: str
    value: int = Field(..., ge=1, le=10)
    comment: Optional[str] = None


class SkillRatingsCreate(BaseModel):
    rated_at: date
    ratings: List[SkillRatingItem] = Field(..., min_length=1)
