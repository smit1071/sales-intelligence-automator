"""Discover official websites and collect company research."""

import os
import re
from pathlib import Path

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from tavily import TavilyClient

from .schemas import ResearchErrorResponse, ResearchRequest
from .scraper import (
    MAX_CONTENT,
    ResearchError,
    ResearchResult,
    clean_lines,
    enough_content,
    http_url,
    public_url,
    scrape_website,
    site_key,
)

URL_SCHEME = re.compile(r"^(?:https?:|[a-z][a-z\d+.-]*://)", re.I)
BARE_WEBSITE = re.compile(
    r"^(?:(?:[\w-]+\.)+[\w-]+\.?|localhost\.?|\[[\da-f:]+\])"
    r"(?::\d+)?(?:[/?#][^\s]*)?$", re.I,
)
LEGAL_SUFFIX = re.compile(r"\b(?:incorporated|inc|llc|ltd|limited|corp|plc)\.?$", re.I)
DESCRIPTOR_SEPARATOR = re.compile(r"\s+[-–—]\s+")


class SearchUnavailable(ResearchError):
    """Tavily could not be used for this request."""


def _search(query: str, domain: str | None = None) -> list[dict]:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    key = os.getenv("TAVILY_API_KEY", "").strip()
    if not key:
        raise SearchUnavailable("Set TAVILY_API_KEY in .env to use Tavily Search.")

    options = {"include_domains": [domain]} if domain else {}
    try:
        response = TavilyClient(api_key=key).search(
            query, max_results=8, include_raw_content=domain is None, timeout=12, **options,
        )
    except Exception:
        raise SearchUnavailable("Tavily Search failed. Check the API key, quota, and network connection.") from None
    return response.get("results", [])


def _words(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _contains(text: str, phrase: str) -> bool:
    return bool(phrase) and f" {phrase} " in f" {text} "


def _lead_parts(lead: str) -> tuple[str, str]:
    lead = re.sub(r",\s*(?=(?:inc|llc|ltd|corp|plc)\b)", " ", lead, flags=re.I)
    name, comma, location = lead.partition(",")
    name, *descriptor = DESCRIPTOR_SEPARATOR.split(name, maxsplit=1)
    if not comma and descriptor:
        location = descriptor[0]
    return _words(LEGAL_SUFFIX.sub("", name.strip())), _words(location)


def _matches_company(name: str, location: str, domain: str, evidence: list[str]) -> bool:
    brand = _words(domain.split(".", 1)[0]).replace(" ", "")
    words = name.split()
    for size in range(len(words), 0, -1):
        candidate = " ".join(words[:size])
        compact = candidate.replace(" ", "")
        if len(compact) < 2 or compact != brand or not any(_contains(text, candidate) for text in evidence):
            continue
        if size == len(words):
            return not location or any(_contains(text, location) for text in evidence)
        if not location:
            inferred = " ".join(words[size:])
            if inferred.startswith(("in ", "near ")):
                inferred = inferred.split(" ", 1)[1]
            locality = inferred.split()
            if len(locality) > 1 and len(locality[-1]) == 2:
                return any(_contains(text, inferred) for text in evidence)
            return any(
                _contains(text, f"{prefix} {inferred}")
                for text in evidence
                for prefix in ("in", "near", "serving", "across", "throughout", "located in")
            )
    return False


def _discover(lead: str) -> tuple[httpx.URL, list[dict]]:
    name, location = _lead_parts(lead)
    if not name:
        raise ResearchError("Enter a company name or a public company website URL.")
    results = _search(f"{lead} official website")
    evidence_by_site: dict[tuple[str, int | None], list[str]] = {}
    origins: dict[tuple[str, int | None], httpx.URL] = {}
    for result in results:
        try:
            url = http_url(result.get("url") or "")
        except ResearchError:
            continue
        site = site_key(url)
        evidence = " ".join(
            (result.get(field) or "")[:24_000] for field in ("title", "content", "raw_content")
        )
        evidence_by_site.setdefault(site, []).append(_words(evidence))
        origin = url.copy_with(path="/", query=None)
        if site not in origins or origin.scheme == "https":
            origins[site] = origin

    matches = [
        origins[site] for site, evidence in evidence_by_site.items()
        if _matches_company(name, location, site[0], evidence)
    ]
    if len(matches) != 1:
        raise ResearchError(
            f"Could not confidently identify the official website for “{lead}”. "
            "Try the company’s website URL or a more specific name and location."
        )
    return public_url(str(matches[0]), allow_unresolved=True), results


def _supplied_website(lead: str) -> httpx.URL | None:
    if URL_SCHEME.match(lead):
        return public_url(lead, allow_unresolved=True)
    if BARE_WEBSITE.fullmatch(lead):
        return public_url(f"https://{lead}", allow_unresolved=True)
    return None


def resolve_website(lead: str) -> tuple[str, list[dict]]:
    """Resolve the website and retain discovery results for later research."""
    try:
        lead = ResearchRequest(lead=lead).lead
    except ValueError:
        raise ResearchError("Enter a nonblank company name or public website URL.") from None
    supplied = _supplied_website(lead)
    if supplied is not None:
        return str(supplied), []
    website, discovery = _discover(lead)
    return str(website), discovery


def find_official_website(lead: str) -> str:
    """Find a company website by name or accept a supplied public URL directly."""
    return resolve_website(lead)[0]


def _add_snippets(result: ResearchResult, website: httpx.URL, rows: list[dict]) -> None:
    for row in rows:
        try:
            source = http_url(row.get("url") or "")
        except ResearchError:
            continue
        if site_key(source) != site_key(website):
            continue
        try:
            public_url(str(source), allow_unresolved=True)
        except ResearchError:
            continue
        snippet = BeautifulSoup((row.get("content") or "")[:4_000], "html.parser").get_text("\n")
        snippet = re.sub(r"(?m)^\s*#{1,6}\s+", "", snippet)
        snippet = re.sub(r"\[([^\]]+)\]\([^)]*\)|\[\.\.\.\]", r"\1", snippet)
        combined = clean_lines(f"{result['content']}\n{snippet}")[:MAX_CONTENT].strip()
        if combined != result["content"]:
            result["content"] = combined
            if str(source) not in result["source_urls"]:
                result["source_urls"].append(str(source))


def supplement_research(lead: str, result: ResearchResult, discovery: list[dict]) -> ResearchResult:
    """Reuse first-party discovery snippets before making a domain-scoped search."""
    result = {**result, "source_urls": result["source_urls"].copy()}
    website = http_url(result["website_url"])
    if not enough_content(result["content"]):
        _add_snippets(result, website, discovery)
    if not enough_content(result["content"]):
        domain = site_key(website)[0]
        rows = _search(f"{lead} company overview services products customers", domain=domain)
        _add_snippets(result, website, rows)
    return result


def research_company(lead: str) -> ResearchResult | ResearchErrorResponse:
    """Use website content first and supplement thin results with indexed company pages."""
    try:
        lead = ResearchRequest(lead=lead).lead
    except ValueError:
        return ResearchErrorResponse(detail="Enter a nonblank company name or public website URL.")

    try:
        website, discovery = resolve_website(lead)
        issue = ""
        try:
            result = scrape_website(website)
        except ResearchError as exc:
            issue = str(exc)
            result = {"website_url": website, "content": "", "source_urls": []}

        if not enough_content(result["content"]):
            try:
                result = supplement_research(lead, result, discovery)
            except ResearchError as exc:
                detail = f"{issue} {exc}" if issue else str(exc)
                return ResearchErrorResponse(detail=detail)
        if not enough_content(result["content"]):
            detail = f"Could not find enough reliable company information for “{lead}”."
            return ResearchErrorResponse(detail=f"{detail} {issue}".strip())
        return result
    except ResearchError as exc:
        return ResearchErrorResponse(detail=str(exc))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lead")
    args = parser.parse_args()
    try:
        print(find_official_website(args.lead))
    except ResearchError as exc:
        parser.exit(1, f"{exc}\n")
