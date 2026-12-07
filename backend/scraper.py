"""Fetch public company websites and extract readable page content."""

import re
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from time import monotonic
from typing import Literal, TypedDict

import httpx
from bs4 import BeautifulSoup
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Route, TimeoutError as PlaywrightTimeout, sync_playwright

MAX_PAGE_BYTES = 2_000_000
MAX_PAGE_TEXT = 6_000
MAX_CONTENT = 18_000
REQUEST_TIMEOUT = 8
MIN_WORDS = 50
REDIRECTS = {301, 302, 303, 307, 308}
ABOUT = re.compile(r"\b(about|our story|who we are|company history)\b", re.I)
OFFERINGS = re.compile(r"\b(services?|products?|solutions?|offerings?|what we do)\b", re.I)
BOILERPLATE = re.compile(
    r"^(accept (all|cookies)|reject (all|cookies)|cookie (policy|settings|preferences)|"
    r"privacy policy|terms of (use|service)|skip to (main )?content|all rights reserved)\b",
    re.I,
)
UNAVAILABLE = re.compile(
    r"\b(access denied|verify (that )?you are human|just a moment|"
    r"domain (is )?for sale|coming soon|page not found)\b",
    re.I,
)
NAT64 = ip_network("64:ff9b::/96")
LOCAL_NAT64 = ip_network("64:ff9b:1::/48")


class ResearchError(ValueError):
    """A research failure that can be shown to the user."""


class ResearchResult(TypedDict):
    website_url: str
    content: str
    source_urls: list[str]


def http_url(value: str) -> httpx.URL:
    try:
        if re.search(r"[\s\\\x00-\x1f\x7f]", value):
            raise ValueError
        url = httpx.URL(value)
        if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
            raise ValueError
        if "%" in url.host or (url.port is not None and not 1 <= url.port <= 65535):
            raise ValueError
        return url.copy_with(fragment=None)
    except (ValueError, httpx.InvalidURL):
        raise ResearchError("Use a public HTTP or HTTPS URL without credentials.") from None


def _public_addresses(url: httpx.URL, *, allow_unresolved: bool = False) -> list[str]:
    host = url.raw_host.decode("ascii").rstrip(".")
    if ("." not in host and ":" not in host) or host.endswith((".localhost", ".local")):
        raise ResearchError("Only public websites are allowed.")
    try:
        answers = socket.getaddrinfo(host, url.port or 0, type=socket.SOCK_STREAM)
    except OSError:
        if allow_unresolved:
            return []
        raise ResearchError(f"Could not resolve {url.host}.") from None

    addresses = set()
    for answer in answers:
        address = ip_address(answer[4][0])
        if isinstance(address, IPv6Address):
            if (
                address.sixtofour or address.teredo or address.is_site_local
                or address.scope_id or address in LOCAL_NAT64
            ):
                raise ResearchError("Only public websites are allowed.")
            if address.ipv4_mapped:
                address = address.ipv4_mapped
            elif address in NAT64:
                address = IPv4Address(address.packed[-4:])
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise ResearchError("Only public websites are allowed.")
        addresses.add(address)
    if not addresses and not allow_unresolved:
        raise ResearchError(f"Could not resolve {url.host}.")
    return [str(address) for address in sorted(addresses, key=lambda item: (item.version, int(item)))]


def public_url(value: str, *, allow_unresolved: bool = False) -> httpx.URL:
    url = http_url(value)
    _public_addresses(url, allow_unresolved=allow_unresolved)
    return url


def site_key(url: httpx.URL) -> tuple[str, int | None]:
    return url.raw_host.decode("ascii").rstrip(".").removeprefix("www."), url.port


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ResearchError("The website request timed out.")
    return min(REQUEST_TIMEOUT, remaining)


def _request(
    client: httpx.Client, url: httpx.URL, deadline: float, user_agent: str, html_only: bool,
) -> httpx.Response:
    for address in _public_addresses(url)[:3]:
        # Connect to the checked IP while keeping the original HTTP host and TLS identity.
        request = httpx.Request(
            "GET",
            url.copy_with(host=address),
            headers={
                "Host": url.netloc.decode("ascii"),
                "User-Agent": user_agent,
                "Accept-Encoding": "identity",
            },
            extensions={
                "sni_hostname": url.raw_host.decode("ascii").rstrip("."),
                "timeout": httpx.Timeout(_remaining(deadline)).as_dict(),
            },
        )
        try:
            response = client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            continue
        try:
            headers = response.headers
            body = bytearray()
            if 200 <= response.status_code < 300:
                mime = headers.get("content-type", "").split(";", 1)[0].lower()
                if html_only and mime not in {"", "text/html", "application/xhtml+xml"}:
                    raise ResearchError("The website URL did not return an HTML page.")
                if headers.get("content-encoding", "identity").lower() != "identity":
                    raise ResearchError("The site returned an unsupported content encoding.")
                for chunk in response.iter_raw():
                    _remaining(deadline)
                    if len(body) + len(chunk) > MAX_PAGE_BYTES:
                        raise ResearchError("The website response exceeded the size limit.")
                    body.extend(chunk)
            return httpx.Response(
                response.status_code, headers=headers, content=bytes(body),
                request=httpx.Request("GET", url),
            )
        finally:
            response.close()
    raise ResearchError(f"Could not connect to {url.host}.")


def _fetch(
    client: httpx.Client, url: httpx.URL, deadline: float, *,
    html_only: bool = True, user_agent: str = "SalesIntelligenceAutomator/0.2",
) -> httpx.Response:
    original_site = site_key(url)
    try:
        for _ in range(5):
            response = _request(client, url, deadline, user_agent, html_only)
            if response.status_code not in REDIRECTS or "location" not in response.headers:
                response.raise_for_status()
                return response
            url = http_url(str(url.join(response.headers["location"])))
            if html_only and site_key(url) != original_site:
                raise ResearchError(f"The page redirected to a different website ({url.host}).")
    except httpx.HTTPStatusError as exc:
        raise ResearchError(f"{url.host} returned HTTP {exc.response.status_code}.") from None
    except (httpx.RequestError, httpx.InvalidURL):
        raise ResearchError(f"Could not finish fetching the page from {url.host}.") from None
    raise ResearchError("The page exceeded the redirect limit.")


def _render(client: httpx.Client, url: httpx.URL) -> tuple[httpx.URL, BeautifulSoup]:
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, timeout=10_000,
                args=[
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ],
            )
            try:
                context = browser.new_context(offline=True, service_workers="block", accept_downloads=False)
                page = context.new_page()
                agent = page.evaluate("navigator.userAgent")
                deadline = monotonic() + 15
                document = _fetch(client, url, deadline, user_agent=agent)
                budget = 8_000_000
                requests_left = 40

                def serve(route: Route) -> None:
                    nonlocal budget, requests_left
                    request = route.request
                    try:
                        requests_left -= 1
                        _remaining(deadline)
                        if requests_left < 0 or request.method != "GET":
                            route.abort()
                            return
                        if request.resource_type == "document" and request.url == str(document.url):
                            resource = document
                        elif request.resource_type in {"script", "stylesheet", "xhr", "fetch"}:
                            resource = _fetch(
                                client, http_url(request.url), deadline, html_only=False, user_agent=agent,
                            )
                        else:
                            route.abort()
                            return
                        budget -= len(resource.content)
                        if budget < 0:
                            route.abort()
                            return
                        headers = {
                            key: value for key, value in resource.headers.items()
                            if key not in {"content-length", "transfer-encoding", "set-cookie"}
                        }
                        route.fulfill(status=resource.status_code, headers=headers, body=resource.content)
                    except ResearchError:
                        route.abort()

                # The offline browser gets network responses only from the checked HTTPX client.
                context.route("**/*", serve)
                context.route_web_socket("**/*", lambda websocket: websocket.close())
                page.goto(str(document.url), wait_until="domcontentloaded", timeout=_remaining(deadline) * 1000)
                try:
                    page.wait_for_function(
                        "(minimum) => document.body?.innerText.trim().split(/\\s+/).length >= minimum",
                        arg=MIN_WORDS, timeout=min(3, _remaining(deadline)) * 1000,
                    )
                except PlaywrightTimeout:
                    pass
                rendered = page.locator("html").evaluate(
                    "(element, limit) => element.outerHTML.slice(0, limit)", MAX_PAGE_BYTES,
                    timeout=_remaining(deadline) * 1000,
                )
                return document.url, BeautifulSoup(rendered, "html.parser")
            finally:
                browser.close()
    except PlaywrightTimeout:
        raise ResearchError(f"Chromium timed out rendering the page from {url.host}.") from None
    except PlaywrightError as exc:
        if "Executable doesn't exist" in str(exc):
            raise ResearchError("Headless Chromium is missing. Run python -m playwright install chromium.") from None
        raise ResearchError(f"Chromium could not render the page from {url.host}.") from None


def clean_lines(text: str) -> str:
    lines = {}
    for line in text.splitlines():
        line = " ".join(line.split())
        key = re.sub(r"[^\w]+", " ", line.casefold()).strip()
        if key and not BOILERPLATE.match(line):
            lines.setdefault(key, line)
    return "\n".join(lines.values())


def enough_content(text: str) -> bool:
    return len(re.findall(r"\b[^\W\d_]{2,}\b", text)) >= MIN_WORDS


def _clean_html(soup: BeautifulSoup) -> str:
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup.select(
        "script, style, noscript, template, svg, nav, footer, aside, form, dialog, "
        ".navbar, .nav-menu, .navigation, [hidden], [aria-hidden='true'], "
        "[role='navigation'], [role='contentinfo'], "
        "[id*='cookie' i], [class*='cookie-banner' i], [class*='cookie-consent' i], "
        "[class*='cookie-notice' i], [class*='cookie-popup' i], "
        "[id*='onetrust' i], [id*='cookiebot' i], [class*='site-footer' i]"
    ):
        tag.decompose()
    primary = soup.select_one("main, [role='main']") or soup.body or soup
    if primary == soup.body:
        for header in primary.find_all("header", recursive=False):
            header.decompose()
    blocks = "h1,h2,h3,h4,h5,h6,p,li,dd,dt,blockquote,div"
    paragraphs = [
        tag.get_text(" ", strip=True) for tag in primary.select(blocks)
        if not tag.select_one(blocks)
    ]
    text = clean_lines("\n".join(paragraphs))
    if not enough_content(text):
        alternate = clean_lines(primary.get_text("\n", strip=True))
        if len(alternate) > len(text):
            text = alternate
    if UNAVAILABLE.search(title) or UNAVAILABLE.search(text[:180]):
        return ""
    return text[:MAX_PAGE_TEXT].strip()


def _relevant_links(soup: BeautifulSoup, url: httpx.URL) -> list[httpx.URL]:
    about, offerings = [], []
    seen = {url.path.rstrip("/")}
    for anchor in soup.select("a[href]"):
        try:
            link = http_url(str(url.join(anchor["href"]))).copy_with(query=None)
        except (ResearchError, httpx.InvalidURL):
            continue
        path = link.path.rstrip("/")
        if site_key(link) != site_key(url) or path in seen:
            continue
        label = link.path.replace("-", " ").replace("_", " ") + " " + anchor.get_text(" ", strip=True)
        if ABOUT.search(label):
            about.append(link)
        elif OFFERINGS.search(label):
            offerings.append(link)
        else:
            continue
        seen.add(path)
    return about[:1] + offerings[:1] + about[1:] + offerings[1:]


def scrape_website(
    website: str, method: Literal["auto", "beautifulsoup", "playwright"] = "auto",
) -> ResearchResult:
    """Collect content from the supplied page and at most two more pages on the site."""
    start = http_url(website)
    sources, errors = [], []
    content = ""
    pending = [start]
    visited = set()
    homepage = start.copy_with(path="/", query=None)
    if start.path not in {"", "/"}:
        pending.append(homepage)

    with httpx.Client(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)) as client:
        while pending and len(visited) < 3:
            url = pending.pop(0)
            if url in visited:
                continue
            visited.add(url)
            final = url
            text = ""
            links = []
            if method != "playwright":
                try:
                    response = _fetch(client, url, monotonic() + REQUEST_TIMEOUT)
                    final = response.url
                    soup = BeautifulSoup(response.content, "html.parser", from_encoding=response.charset_encoding)
                    links = _relevant_links(soup, final)
                    text = _clean_html(soup)
                except ResearchError as exc:
                    errors.append(str(exc))
            if method == "playwright" or (method == "auto" and not enough_content(text)):
                try:
                    rendered_url, soup = _render(client, final)
                    rendered_links = _relevant_links(soup, rendered_url)
                    rendered_text = _clean_html(soup)
                    links = list(dict.fromkeys(rendered_links + links))
                    if len(rendered_text) > len(text):
                        final, text = rendered_url, rendered_text
                except ResearchError as exc:
                    errors.append(str(exc))
            if url == start and start.path in {"", "/"}:
                homepage = final.copy_with(path="/", query=None)
            pending.extend(link for link in links if link not in pending and link not in visited)
            combined = clean_lines(f"{content}\n{text}")
            if combined != content:
                content = combined
                if str(final) not in sources:
                    sources.append(str(final))

    if not content:
        raise ResearchError(errors[-1] if errors else f"No useful company text was found on {start.host}.")
    return {"website_url": str(homepage), "content": content[:MAX_CONTENT], "source_urls": sources}


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--method", choices=["auto", "beautifulsoup", "playwright"], default="auto")
    args = parser.parse_args()
    try:
        print(json.dumps(scrape_website(args.url, args.method), indent=2))
    except ResearchError as exc:
        parser.exit(1, f"{exc}\n")
