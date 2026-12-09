from typing import Literal
from pydantic import BaseModel, Field


class ProviderSummary(BaseModel):
    base_url: str
    model: str


class ProviderConfig(BaseModel):
    base_url: str
    model: str
    api_key: str = "ollama"
    send_image: bool = True
    fast_mode: bool = True
    num_ctx: int = Field(default=8192, ge=2048, le=131072)

    def to_summary(self) -> ProviderSummary:
        return ProviderSummary(base_url=self.base_url, model=self.model)


class BlueprintRegion(BaseModel):
    id: str = Field(..., min_length=1)
    role: str = Field(..., min_length=1)
    position: str = Field(..., min_length=1)
    label: str = Field(..., min_length=1)
    description: str = ""


class Blueprint(BaseModel):
    page_title: str = Field(..., min_length=1)
    layout_type: str = Field(..., min_length=1)
    regions: list[BlueprintRegion] = Field(..., min_length=1)


class BoundingBox(BaseModel):
    x: float
    y: float
    width: float
    height: float


class DriftReport(BaseModel):
    missing_ids: list[str] = Field(default_factory=list)
    extra_ids: list[str] = Field(default_factory=list)
    order_inversions: list[str] = Field(default_factory=list)
    has_drift: bool = False


class InspectionIssue(BaseModel):
    category: str
    severity: Literal["high", "medium", "low"] = "medium"
    message: str


class VisualEval(BaseModel):
    visual_score: int = Field(ge=0, le=30)
    visual_feedback: str
    recommendations: list[str] = Field(default_factory=list)


class InspectionReport(BaseModel):
    total_score: int = Field(ge=0, le=100)
    structure_score: int = Field(ge=0, le=35)
    layout_score: int = Field(ge=0, le=35)
    accessibility_score: int = Field(ge=0, le=35)
    visual_score: int = Field(ge=0, le=30)
    desktop_screenshot: str
    mobile_screenshot: str | None = None
    console_errors: list[str] = Field(default_factory=list)
    network_warnings: list[str] = Field(default_factory=list)
    desktop_overflow: bool = False
    mobile_overflow: bool = False
    blueprint_boxes: dict[str, BoundingBox] = Field(default_factory=dict)
    drift: DriftReport = Field(default_factory=DriftReport)
    visual_feedback: str = ""
    recommendations: list[str] = Field(default_factory=list)
    issues: list[InspectionIssue] = Field(default_factory=list)


class StageOutput(BaseModel):
    html_file: str | None = None
    provider: ProviderSummary
    latency_ms: int = Field(ge=0)
    style_preset: str | None = None
    used_vision: bool = True
    report: InspectionReport


class RunResult(BaseModel):
    run_id: str
    mode: Literal["sketch", "audit", "audit_image"] = "sketch"
    created_at: str
    notes: str = ""
    sketch_file: str | None = None
    blueprint: Blueprint | None = None
    baseline: StageOutput
    polished: StageOutput | None = None


class AppsScriptBundle(BaseModel):
    code_gs: str = Field(..., min_length=1)
    index_html: str = Field(..., min_length=1)
    styles_html: str = Field(..., min_length=1)
    scripts_html: str = Field(..., min_length=1)
