from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints

NonBlankText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead: NonBlankText = Field(
        description="A company website URL or a company name with an optional location.",
        examples=["https://example.com", "Contoso, Seattle"],
    )


class SalesBriefContent(BaseModel):
    company_name: NonBlankText
    company_overview: NonBlankText
    core_product_or_service: NonBlankText
    target_customer_or_audience: NonBlankText
    b2b_qualification: Literal["Yes", "No"]
    qualification_reasoning: NonBlankText
    discovery_questions: list[NonBlankText] = Field(
        min_length=3,
        max_length=3,
        description="Three specific sales discovery questions tailored to the company.",
    )


class SalesBrief(SalesBriefContent):
    website_url: HttpUrl
    source_urls: list[HttpUrl] = Field(min_length=1)


class ResearchErrorResponse(BaseModel):
    detail: NonBlankText = Field(description="Why the company could not be researched.")
