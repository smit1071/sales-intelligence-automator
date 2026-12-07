"""Streamlit interface for the Sales Intelligence Automator API."""

import os
import re

import httpx
import streamlit as st
from pydantic import ValidationError

from backend.schemas import ResearchErrorResponse, SalesBrief

TITLE = "Sales Intelligence Automator"
DEFAULT_API_URL = "http://localhost:8000/analyze"


def plain_text(text: str) -> str:
    """Escape Markdown so research text displays as text."""
    return re.sub(r"([\\`*_{}\[\]()<>#+\-.!|~:$])", r"\\\1", text)


def request_brief(lead: str) -> SalesBrief | None:
    url = os.getenv("SALES_API_URL", "").strip() or DEFAULT_API_URL
    try:
        response = httpx.post(
            url,
            json={"lead": lead},
            timeout=httpx.Timeout(180, connect=5),
            trust_env=False,
        )
        response.raise_for_status()
    except httpx.TimeoutException:
        st.error("Analysis timed out. Try again in a moment.")
        return None
    except (httpx.RequestError, httpx.InvalidURL):
        st.error("Could not connect to the FastAPI backend. Check that it is running and the API URL is correct.")
        return None
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            st.error("The analysis endpoint is unavailable. Check that the current FastAPI backend is running.")
        else:
            try:
                error = ResearchErrorResponse.model_validate_json(exc.response.content)
                st.error(plain_text(error.detail))
            except ValidationError:
                st.error(f"The backend could not complete the analysis (HTTP {exc.response.status_code}).")
        return None

    try:
        return SalesBrief.model_validate_json(response.content)
    except ValidationError:
        st.error("The backend returned an invalid sales brief.")
        return None


def show_brief(brief: SalesBrief) -> None:
    st.subheader(plain_text(brief.company_name))
    st.markdown(f"**Website URL**  \n<{brief.website_url}>")
    st.markdown(f"**Company overview**  \n{plain_text(brief.company_overview)}")
    st.markdown(f"**Core product or service**  \n{plain_text(brief.core_product_or_service)}")
    st.markdown(f"**Target customer or audience**  \n{plain_text(brief.target_customer_or_audience)}")

    color = "green" if brief.b2b_qualification == "Yes" else "red"
    st.markdown(f"**B2B qualification** · :{color}[**{brief.b2b_qualification}**]")
    st.markdown(f"**Qualification reasoning**  \n{plain_text(brief.qualification_reasoning)}")

    st.markdown("**Sales discovery questions**")
    st.markdown("\n".join(
        f"{index}. {plain_text(question)}" for index, question in enumerate(brief.discovery_questions, 1)
    ))
    st.markdown("**Source URLs**")
    st.markdown("\n".join(f"- <{url}>" for url in brief.source_urls))


st.set_page_config(page_title=TITLE)
st.title(TITLE)

with st.form("lead_form", border=False):
    lead = st.text_input("Company website or name", placeholder="Company name, City or https://example.com")
    submitted = st.form_submit_button("Analyze Lead", type="primary")

if submitted:
    lead = lead.strip()
    if not lead:
        st.error("Enter a company website or name.")
    else:
        with st.spinner("Analyzing lead…"):
            brief = request_brief(lead)
        if brief is not None:
            st.session_state["latest_brief"] = brief

if "latest_brief" in st.session_state:
    st.divider()
    show_brief(st.session_state["latest_brief"])
