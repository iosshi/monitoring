from decimal import Decimal
from pydantic import BaseModel, Field, HttpUrl, model_validator
from enum import Enum


class AnalysisStatus(str, Enum):
    INITIALIZED = "initialized"
    SIGNIFICANT = "significant"
    INSIGNIFICANT = "insignificant"
    UNCERTAIN = "uncertain"



class CompetitorOffer(BaseModel):
    source_url: HttpUrl
    product_name: str | None = None
    price: Decimal | None = Field(default=None, ge=0)
    currency: str | None = None

    discount: str | None = None
    availability: str | None = None

    delivery_conditions: str | None = None
    payment_conditions: str | None = None
    warranty_conditions: str | None = None

class OfferChange(BaseModel):
    field: str
    old_value: str | None = None
    new_value: str | None = None
    explanation: str


class AnalysisResult(BaseModel):
    status: AnalysisStatus
    current_snapshot: CompetitorOffer | None = None
    changes: list[OfferChange] = Field(default_factory=list)
    explanation: str

    @model_validator(mode="after")
    def check_decision(self):
        if self.status != AnalysisStatus.UNCERTAIN and self.current_snapshot is None:
            raise ValueError("A definite decision requires current_snapshot")
        if self.status == AnalysisStatus.INITIALIZED and self.changes:
            raise ValueError("An initial snapshot has no previous values to compare")
        if self.status == AnalysisStatus.SIGNIFICANT and not self.changes:
            raise ValueError("A significant decision requires at least one change")
        if any(not change.field.strip() for change in self.changes):
            raise ValueError("A change must identify the changed field")
        return self

class AnalysisRequest(BaseModel):
    source_url: HttpUrl

    product_description: str
    page_title: str = ""
    page_text: str = Field(min_length=1)

    previous_snapshot: CompetitorOffer | None = None
    significance_criteria: list[str] = Field(min_length=1)
