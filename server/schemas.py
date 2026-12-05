from typing import Optional
from pydantic import BaseModel, Field


class MailPayload(BaseModel):
    sender: str = ""
    subject: str = ""
    body: str = ""
    provider: str = "Kurumsal API"
    recipient: Optional[str] = None
    message_id: Optional[str] = None
    mail_url: Optional[str] = None


class AnalyzeResponse(BaseModel):
    is_phishing: bool
    label: int
    risk_score: float
    probability: float
    provider: str
    alert_id: Optional[int] = None
    target_url: Optional[str] = None


class AlertItem(BaseModel):
    id: int
    alert_uid: str
    provider: str
    recipient: str
    sender: str
    subject: str
    risk_score: float
    probability: float
    message_id: Optional[str] = None
    mail_url: Optional[str] = None
    target_url: str
    created_at: str


class FeedbackPayload(BaseModel):
    sender: str = ""
    subject: str = ""
    body: str = ""
    label: int = Field(..., description="0 = Safe, 1 = Phishing")
    provider: str = "Kurumsal API"
    recipient: Optional[str] = None
    model_pred: Optional[int] = None
    model_proba: Optional[float] = None
