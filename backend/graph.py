"""Run lead research and sales analysis in a single LangGraph workflow."""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from . import scraper
from .llm import AnalysisError, analyze_company
from .schemas import SalesBrief
from .scraper import MAX_CONTENT, ResearchError
from .search import SearchUnavailable, resolve_website, supplement_research


class LeadState(TypedDict, total=False):
    lead: str
    company_name: str
    resolved_url: str
    website_url: str
    content: str
    source_urls: list[str]
    discovery: list[dict]
    research_issue: str
    sales_brief: SalesBrief
    error: str
    error_status: int


def resolve_lead(state: LeadState) -> LeadState:
    try:
        website, discovery = resolve_website(state["lead"])
    except SearchUnavailable as exc:
        return {"error": str(exc), "error_status": 503}
    except ResearchError as exc:
        return {"error": str(exc)}
    return {
        "resolved_url": website, "website_url": website, "discovery": discovery,
        "content": "", "source_urls": [],
    }


def scrape_website(state: LeadState) -> LeadState:
    try:
        result = scraper.scrape_website(state["resolved_url"], method="beautifulsoup")
    except ResearchError as exc:
        return {"research_issue": str(exc)}
    return {
        "website_url": result["website_url"], "content": result["content"],
        "source_urls": result["source_urls"],
    }


def dynamic_scrape(state: LeadState) -> LeadState:
    try:
        result = scraper.scrape_website(state["resolved_url"], method="playwright")
    except ResearchError as exc:
        return {"research_issue": str(exc)}
    combined = scraper.clean_lines(f"{state['content']}\n{result['content']}")[:MAX_CONTENT].strip()
    sources = state["source_urls"]
    if combined != state["content"]:
        sources = list(dict.fromkeys(sources + result["source_urls"]))
    return {"website_url": result["website_url"], "content": combined, "source_urls": sources}


def search_fallback(state: LeadState) -> LeadState:
    try:
        result = supplement_research(state["lead"], {
            "website_url": state["website_url"], "content": state["content"],
            "source_urls": state["source_urls"],
        }, state["discovery"])
    except SearchUnavailable as exc:
        return {"error": str(exc), "error_status": 503}
    except ResearchError as exc:
        return {"error": str(exc)}
    if not _has_research(result["content"], result["source_urls"]):
        detail = "Could not find enough reliable company information to write a sales brief."
        if state.get("research_issue"):
            detail = f"{detail} {state['research_issue']}"
        return {"error": detail}
    return {
        "website_url": result["website_url"], "content": result["content"],
        "source_urls": result["source_urls"],
    }


def analyze_lead(state: LeadState) -> LeadState:
    try:
        brief = analyze_company(state["website_url"], state["content"], state["source_urls"])
    except AnalysisError as exc:
        return {"error": str(exc), "error_status": exc.status_code}
    return {"company_name": brief.company_name, "sales_brief": brief}


def _has_research(content: str, source_urls: list[str]) -> bool:
    return bool(source_urls) and scraper.enough_content(content)


def _ready(state: LeadState) -> bool:
    return _has_research(state["content"], state["source_urls"])


workflow = StateGraph(LeadState)
workflow.add_node("resolve_lead", resolve_lead)
workflow.add_node("scrape_website", scrape_website)
workflow.add_node("dynamic_scrape", dynamic_scrape)
workflow.add_node("search_fallback", search_fallback)
workflow.add_node("analyze_lead", analyze_lead)

workflow.add_edge(START, "resolve_lead")
workflow.add_conditional_edges("resolve_lead", lambda state: "end" if state.get("error") else "scrape", {
    "end": END, "scrape": "scrape_website",
})
workflow.add_conditional_edges("scrape_website", _ready, {True: "analyze_lead", False: "dynamic_scrape"})
workflow.add_conditional_edges("dynamic_scrape", _ready, {True: "analyze_lead", False: "search_fallback"})
workflow.add_conditional_edges("search_fallback", lambda state: "end" if state.get("error") else "analyze", {
    "end": END, "analyze": "analyze_lead",
})
workflow.add_edge("analyze_lead", END)

analysis_graph = workflow.compile()
