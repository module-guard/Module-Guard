from pydantic import BaseModel, ConfigDict, Field


class Risk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    risk_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=300)
    path: list[str] = Field(min_length=1, max_length=20)
    source_file: str = Field(min_length=1, max_length=500)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    finding_ids: list[str] = Field(min_length=1, max_length=20)
    condition: str = Field(min_length=1, max_length=2000)
    reasoning: str = Field(min_length=1, max_length=4000)
    recommendation: str = Field(min_length=1, max_length=4000)


class ModelReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(max_length=4000)
    risks: list[Risk] = Field(max_length=20)
