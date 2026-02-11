from datetime import datetime, timedelta, timezone
from typing import Literal
from pydantic import BaseModel, Field
import uuid
import re


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class CadenceStep(BaseModel):
    """A single step in the cadence: action type + wait time after."""
    action: Literal["email", "call"]
    interval: str  # e.g., "4h", "30m", "1d"

    def get_interval_timedelta(self) -> timedelta:
        """Parse interval string like '10s', '4h', '30m', '1d' into timedelta."""
        match = re.match(r"^(\d+)(s|m|h|d)$", self.interval.lower())
        if not match:
            raise ValueError(f"Invalid interval format: {self.interval}. Use '10s', '4h', '30m', '1d'")

        value = int(match.group(1))
        unit = match.group(2)

        if unit == "s":
            return timedelta(seconds=value)
        elif unit == "m":
            return timedelta(minutes=value)
        elif unit == "h":
            return timedelta(hours=value)
        elif unit == "d":
            return timedelta(days=value)


class CadenceConfig(BaseModel):
    start_time: datetime = Field(default_factory=utc_now)
    steps: list[CadenceStep] = Field(
        default_factory=lambda: [CadenceStep(action="email", interval="24h")]
    )

    @classmethod
    def from_list(cls, steps_list: list[dict], start_time: datetime | None = None) -> "CadenceConfig":
        """
        Create from list format. Supports both:
        - [{"call": "4h"}, {"email": "4h"}]  (action as key, interval as value)
        - [{"action": "email", "interval": "1s"}, {"action": "call", "interval": "10s"}]
        """
        steps = []
        for step_dict in steps_list:
            if "action" in step_dict:
                # Explicit format: {"action": "email", "interval": "1s"}
                action = step_dict["action"]
                interval = step_dict.get("interval", "0m")
                steps.append(CadenceStep(action=action, interval=interval))
            else:
                # Key-value format: {"email": "1s"} (one step per dict)
                for action, interval in step_dict.items():
                    steps.append(CadenceStep(action=action, interval=interval))
        return cls(
            start_time=start_time or utc_now(),
            steps=steps,
        )


class OutreachRequest(BaseModel):
    case_name: str
    borrower_name: str
    borrower_email: str
    borrower_phone: str | None = None
    missing_documents: list[str] = []
    missing_fields: list[str] = []
    cadence: CadenceConfig | list[dict[str, str]] = Field(default_factory=CadenceConfig)
    company_name: str = "LoanOps"

    def model_post_init(self, __context) -> None:
        # Convert list format [{"call": "4h"}, {"email": "4h"}] to CadenceConfig
        if isinstance(self.cadence, list):
            object.__setattr__(self, "cadence", CadenceConfig.from_list(self.cadence))


class OutreachTask(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    case_name: str
    attempt_number: int
    channel: Literal["email", "call"]
    scheduled_time: datetime
    status: Literal["pending", "sent", "completed", "cancelled", "failed"] = "pending"
    gcp_task_name: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class OutreachSequence(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    case_name: str
    request: OutreachRequest
    tasks: list[OutreachTask] = []
    status: Literal["active", "completed", "cancelled"] = "active"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class ExecuteTaskPayload(BaseModel):
    sequence_id: str
    task_id: str
    case_name: str
    attempt_number: int
    channel: Literal["email", "call"]
    borrower_name: str
    borrower_email: str
    borrower_phone: str | None
    missing_documents: list[str]
    missing_fields: list[str]
    company_name: str


class BorrowerResponsePayload(BaseModel):
    case_name: str
    response_type: Literal["email", "document_upload", "call"]
    content: str | None = None


# --- Result Models ---

class VoiceCallResult(BaseModel):
    """Result from voice webhook for call completion."""
    call_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    status: Literal["picked_up", "voicemail"]
    transcript: str
    summary: str | None = None
    duration: int = 0  # seconds
    lead_name: str | None = None
    phone_number: str
    sentiment: str | None = None  # "Neutral", "Positive", "Negative"
    score: int | None = None  # 0-100
    timestamp: datetime = Field(default_factory=utc_now)

    @classmethod
    def from_webhook_payload(cls, payload: dict) -> "VoiceCallResult":
        """Parse Flair voice webhook payload into VoiceCallResult."""
        # Flair sends data at root level, not nested under "request"
        flair_status = payload.get("status", "")
        # Flair uses "Pick-up" for answered calls, "Ghost Call or Voicemail" for voicemail
        status = "picked_up" if flair_status == "Pick-up" else "voicemail"
        return cls(
            call_id=str(uuid.uuid4()),
            status=status,
            transcript=payload.get("transcript", ""),
            summary=payload.get("summary"),
            duration=payload.get("duration", 0),
            lead_name=payload.get("lead_name"),
            phone_number=payload.get("phone_number", ""),
            sentiment=payload.get("sentiment"),
            score=payload.get("score"),
        )
