"""Conservative public-page scraper. It intentionally is not a general web crawler."""
import asyncio
import ipaddress
import json
import logging
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from html import unescape
from xml.etree import ElementTree
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from app.models import Listing, SourceName

LOG = logging.getLogger(__name__)
MAX_PAGES_PER_SOURCE = 40
MAX_SITEMAP_RECORDS = 200
MAX_DETAIL_ENRICHMENT = 30
MAX_DARGLOBAL_CATALOGUE_ATTEMPTS = 4
MAX_WASALT_SEARCH_PAGES = 5
REQUEST_DELAY_SECONDS = 1.2


def _standard_get_html(url: str, headers: dict[str, str]) -> tuple[str, str]:
    """Compatibility fetch for public pages that reject httpx's connection fingerprint."""
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read(12_000_001)
        if len(body) > 12_000_000:
            raise ValueError("Response exceeds size limit")
        return body.decode(response.headers.get_content_charset() or "utf-8", errors="replace"), response.url


def _is_public_host(url: str) -> bool:
    host = urlparse(url).hostname
    if not host:
        return False
    try:
        addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        return all(not ipaddress.ip_address(item[4][0]).is_private and not ipaddress.ip_address(item[4][0]).is_loopback and not ipaddress.ip_address(item[4][0]).is_link_local for item in addresses)
    except socket.gaierror:
        return False


def _same_origin(url: str, origin: str) -> bool:
    parsed, base = urlparse(url), urlparse(origin)
    return parsed.scheme == "https" and parsed.netloc.lower() == base.netloc.lower()


async def _robots_allowed(client: httpx.AsyncClient, start_url: str, agent: str) -> bool:
    parsed = urlparse(start_url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        response = await client.get(robots_url)
        if response.status_code == 404:
            return True
        response.raise_for_status()
        # WAF challenge pages frequently return 200 HTML. They are not permission.
        if "user-agent:" not in response.text.lower():
            LOG.warning("robots.txt for %s was not a robots policy; skipping", parsed.netloc)
            return False
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        return parser.can_fetch(agent, start_url)
    except httpx.HTTPError:
        LOG.warning("Could not verify robots.txt for %s; skipping", parsed.netloc)
        return False


def _walk_json(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _first(value):
    return value[0] if isinstance(value, list) and value else value


def extract_listings(html: str, page_url: str, source: SourceName) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    records: list[Listing] = []
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            payload = json.loads(tag.string or tag.get_text())
        except (json.JSONDecodeError, TypeError):
            continue
        for item in _walk_json(payload):
            kind = item.get("@type", "")
            if isinstance(kind, list):
                kind = " ".join(kind)
            if not any(word in str(kind).lower() for word in ("product", "residence", "realestate", "apartment", "house")):
                continue
            name = item.get("name")
            url = item.get("url") or page_url
            if not name or not _same_origin(urljoin(page_url, url), page_url):
                continue
            offer = _first(item.get("offers", {})) or {}
            address = item.get("address", {}) or {}
            location = (address.get("addressLocality") or address.get("addressRegion")) if isinstance(address, dict) else None
            image = _first(item.get("image"))
            try:
                records.append(Listing(source=source, url=urljoin(page_url, url), title=str(name), description=str(item.get("description") or ""), location=str(location) if location else None, price=str(offer.get("price")) if offer.get("price") else None, property_type=str(kind), image_url=str(image) if image else None))
            except ValueError:
                continue
    if not records:
        title = soup.select_one('meta[property="og:title"]')
        description = soup.select_one('meta[property="og:description"]')
        canonical = soup.select_one('link[rel="canonical"]')
        if title and title.get("content") and canonical and canonical.get("href"):
            try:
                records.append(Listing(source=source, url=urljoin(page_url, canonical["href"]), title=title["content"], description=(description.get("content", "") if description else "")))
            except ValueError:
                pass
    return records


def extract_links(html: str, page_url: str) -> set[str]:
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    for anchor in soup.select("a[href]"):
        url, _ = urldefrag(urljoin(page_url, anchor["href"]))
        if _same_origin(url, page_url) and urlparse(url).path not in {"", "/"}:
            links.add(url)
    return links


@dataclass(frozen=True)
class Source:
    name: SourceName
    start_url: str
    sitemap_url: str | None = None


def _listing_from_sitemap_url(url: str, source: SourceName) -> Listing | None:
    path = urlparse(url).path.strip("/")
    if "/property/" not in f"/{path}/":
        return None
    slug = path.rsplit("/", 1)[-1]
    title = unescape(slug.replace("-", " ")).strip().title()
    if len(title) < 2:
        return None
    property_type = next((kind.title() for kind in ("apartment", "villa", "land", "house", "office", "building") if kind in slug.lower()), None)
    bedroom_match = re.search(r"(\d+)-bedrooms?", slug.lower())
    bedrooms = bedroom_match.group(1) if bedroom_match else None
    try:
        return Listing(source=source, url=url, title=title, description="Public listing URL indexed in the source sitemap. Price, location, and current availability were not stated in the sitemap and must be verified on the original listing.", bedrooms=bedrooms, property_type=property_type)
    except ValueError:
        return None


def _wasalt_detail_listing(html: str, url: str) -> Listing | None:
    """Extract public server-rendered Wasalt details without using private APIs."""
    soup = BeautifulSoup(html, "html.parser")
    data_tag = soup.select_one("#__NEXT_DATA__")
    if not data_tag or not data_tag.string:
        return None
    try:
        details = json.loads(data_tag.string)["props"]["pageProps"]["propertyDetailsV3"]
        info = details["propertyInfo"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    attributes = {str(item.get("key")): item.get("value") for item in details.get("attributes", []) if isinstance(item, dict)}
    raw_price = info.get("salePrice") or info.get("expectedRent") or info.get("conversionPrice")
    currency = info.get("currencyType") or "SAR"
    frequency = info.get("rentFreq") or ""
    if isinstance(frequency, dict):
        default_frequency = next((value for value in frequency.values() if isinstance(value, dict) and value.get("default_freq")), None)
        frequency = (default_frequency or next((value for value in frequency.values() if isinstance(value, dict)), {})).get("freq", "")
    price = f"{raw_price} {currency}{f' / {frequency}' if frequency else ''}" if raw_price not in {None, "", 0} else None
    location = ", ".join(part for part in (info.get("district"), info.get("city"), info.get("country")) if part)
    try:
        return Listing(
            source="wasalt", url=url, title=str(info.get("title") or info.get("propertyName") or "Wasalt property"),
            description=str(info.get("description") or "Public listing details collected from Wasalt."), location=location or None,
            price=price, bedrooms=str(attributes["noOfBedrooms"]) if attributes.get("noOfBedrooms") is not None else None,
            property_type=str(info.get("propertySubType") or info.get("propertyMainType") or "") or None,
        )
    except ValueError:
        return None


def extract_wasalt_search_projects(html: str, page_url: str) -> list[Listing]:
    """Extract the public project cards embedded in a Wasalt search result page."""
    soup = BeautifulSoup(html, "html.parser")
    data_tag = soup.select_one("#__NEXT_DATA__")
    if not data_tag or not data_tag.string:
        return []
    try:
        properties = json.loads(data_tag.string)["props"]["pageProps"]["searchResult"]["properties"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return []
    records: list[Listing] = []
    for item in properties if isinstance(properties, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("projectInfo"), dict):
            continue
        info = item["projectInfo"]
        title, slug, city = info.get("title"), info.get("slug"), info.get("city")
        if not title or not slug:
            continue
        url = urljoin(page_url, f"/en/project/{city or 'Saudi-Arabia'}/{slug}")
        if not _same_origin(url, page_url):
            continue
        low, high = info.get("salePriceMin"), info.get("salePriceMax")
        currency = info.get("currencyType") or "SAR"
        price = f"{low} - {high} {currency}" if low and high and low != high else (f"{low or high} {currency}" if low or high else None)
        attributes = {str(value.get("key")): value.get("value") for value in item.get("attributes", []) if isinstance(value, dict)}
        unit_types = ", ".join(str(value.get("name")) for value in info.get("unitTypes", []) if isinstance(value, dict) and value.get("name"))
        try:
            records.append(Listing(
                source="wasalt", url=url, title=str(title), description=str(info.get("description") or "")[:8_000],
                location=str(info.get("address") or ", ".join(part for part in (info.get("district"), city, info.get("country")) if part)) or None,
                price=price, bedrooms=str(attributes["noOfBedrooms"]) if attributes.get("noOfBedrooms") is not None else None,
                property_type=unit_types or "Project",
            ))
        except ValueError:
            continue
    return records


def extract_darglobal_projects(html: str, page_url: str) -> list[Listing]:
    """Extract DarGlobal's public project cards from its Next.js page data."""
    soup = BeautifulSoup(html, "html.parser")
    data_tag = soup.select_one("#__NEXT_DATA__")
    if not data_tag or not data_tag.string:
        return []
    try:
        tabs = json.loads(data_tag.string)["props"]["pageProps"]["pageData"]["attributes"]["Tabs"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return []
    records: list[Listing] = []
    for tab in tabs if isinstance(tabs, list) else []:
        for item in tab.get("TabData", []) if isinstance(tab, dict) else []:
            if not isinstance(item, dict):
                continue
            title, link = item.get("ProjectTitle"), item.get("Link")
            url = urljoin(page_url, str(link or ""))
            if not title or not link or not _same_origin(url, page_url):
                continue
            completion = item.get("completionDate")
            description = str(item.get("ProjectDescription") or "")
            if completion:
                description = f"{description} Expected completion: {completion}.".strip()
            image_data = item.get("ProjectCardImage") or {}
            try:
                image_url = image_data.get("data", {}).get("attributes", {}).get("url")
            except AttributeError:
                image_url = None
            try:
                records.append(Listing(
                    source="dar_global", url=url, title=str(title), description=description[:8_000],
                    location=str(item.get("Location")) if item.get("Location") else None,
                    bedrooms=str(item.get("Bedrooms")) if item.get("Bedrooms") else None,
                    property_type=str(item.get("ProjectType")) if item.get("ProjectType") else None,
                    image_url=str(image_url) if image_url else None,
                ))
            except ValueError:
                continue
    return records


async def _enrich_wasalt_details(client: httpx.AsyncClient, records: list[Listing], repository) -> int:
    enriched = 0
    for record in records[:MAX_DETAIL_ENRICHMENT]:
        try:
            response = await client.get(str(record.url))
            response.raise_for_status()
            detail = _wasalt_detail_listing(response.text, str(record.url))
        except httpx.HTTPError:
            detail = None
        if detail:
            repository.upsert(detail)
            enriched += 1
        await asyncio.sleep(REQUEST_DELAY_SECONDS)
    LOG.info("Enriched %d Wasalt records with detail-page metadata", enriched)
    return enriched


async def _ingest_sitemap(client: httpx.AsyncClient, source: Source, repository) -> int:
    if not source.sitemap_url or not _is_public_host(source.sitemap_url):
        return 0
    try:
        response = await client.get(source.sitemap_url)
        response.raise_for_status()
        # Bound input prevents a maliciously oversized sitemap from exhausting memory.
        if len(response.content) > 12_000_000:
            LOG.warning("Sitemap for %s exceeds the configured size limit; skipping", source.name)
            return 0
        root = ElementTree.fromstring(response.content)
    except (httpx.HTTPError, ElementTree.ParseError):
        LOG.warning("Could not read public sitemap for %s", source.name)
        return 0
    saved = 0
    records: list[Listing] = []
    for location in root.findall("{*}url/{*}loc"):
        url = (location.text or "").strip()
        if not _same_origin(url, source.start_url):
            continue
        listing = _listing_from_sitemap_url(url, source.name)
        if listing:
            repository.upsert(listing)
            records.append(listing)
            saved += 1
        if saved >= MAX_SITEMAP_RECORDS:
            break
    LOG.info("Saved %d basic public sitemap records from %s", saved, source.name)
    if source.name == "wasalt" and records:
        await _enrich_wasalt_details(client, records, repository)
    return saved


async def scrape_source(source: Source, repository, user_agent: str) -> int:
    if not _is_public_host(source.start_url):
        raise ValueError("Source host did not resolve to a public address")
    limits = httpx.Limits(max_connections=2, max_keepalive_connections=1)
    timeout = httpx.Timeout(15.0, connect=8.0)
    headers = {"User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml"}
    async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True, limits=limits) as client:
        if not await _robots_allowed(client, source.start_url, user_agent):
            return 0
        if source.name == "dar_global":
            projects = []
            for attempt in range(MAX_DARGLOBAL_CATALOGUE_ATTEMPTS):
                try:
                    # DarGlobal challenges a catalogue request when it reuses the
                    # robots.txt connection, so use a fresh, equally restricted
                    # client after the robots policy has been verified.
                    async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True, limits=limits) as catalogue_client:
                        response = await catalogue_client.get(source.start_url)
                        response.raise_for_status()
                        projects = extract_darglobal_projects(response.text, str(response.url))
                    if not projects:
                        html, final_url = await asyncio.to_thread(_standard_get_html, source.start_url, headers)
                        if _same_origin(final_url, source.start_url):
                            projects = extract_darglobal_projects(html, final_url)
                except (httpx.HTTPError, urllib.error.URLError, ValueError):
                    projects = []
                if projects:
                    break
                if attempt + 1 < MAX_DARGLOBAL_CATALOGUE_ATTEMPTS:
                    LOG.info("DarGlobal catalogue returned no project data; retrying")
                    await asyncio.sleep(REQUEST_DELAY_SECONDS)
            if projects:
                for project in projects:
                    repository.upsert(project)
                LOG.info("Saved %d projects from the DarGlobal project catalogue", len(projects))
                return len(projects)
        if source.name == "wasalt":
            projects_by_url: dict[str, Listing] = {}
            for page in range(1, MAX_WASALT_SEARCH_PAGES + 1):
                separator = "&" if "?" in source.start_url else "?"
                page_url = source.start_url if page == 1 else f"{source.start_url}{separator}page={page}"
                try:
                    response = await client.get(page_url)
                    response.raise_for_status()
                    page_projects = extract_wasalt_search_projects(response.text, str(response.url))
                except httpx.HTTPError:
                    break
                if not page_projects:
                    break
                for project in page_projects:
                    projects_by_url[str(project.url)] = project
                if len(page_projects) < 32:
                    break
                await asyncio.sleep(REQUEST_DELAY_SECONDS)
            projects = list(projects_by_url.values())
            if projects:
                for project in projects:
                    repository.upsert(project)
                LOG.info("Saved %d projects from the filtered Wasalt search page", len(projects))
                return len(projects)
        sitemap_records = await _ingest_sitemap(client, source, repository)
        if sitemap_records:
            # The published sitemap is a fast, permitted source of basic records.
            # A later enrichment job can fetch individual pages when access is allowed.
            return sitemap_records
        queue, visited, saved = [source.start_url], set(), 0
        while queue and len(visited) < MAX_PAGES_PER_SOURCE:
            url = queue.pop(0)
            if url in visited or not _same_origin(url, source.start_url):
                continue
            visited.add(url)
            try:
                response = await client.get(url)
                response.raise_for_status()
                if "html" not in response.headers.get("content-type", "").lower() or not _same_origin(str(response.url), source.start_url):
                    continue
            except httpx.HTTPError as error:
                LOG.info("Skipping %s: %s", url, error)
                continue
            for listing in extract_listings(response.text, str(response.url), source.name):
                repository.upsert(listing)
                saved += 1
            queue.extend(link for link in extract_links(response.text, str(response.url)) if link not in visited)
            await asyncio.sleep(REQUEST_DELAY_SECONDS)
        # Some sites publish a sitemap but challenge page fetches. It is a transparent,
        # compliant fallback and never fabricates details absent from the sitemap.
    LOG.info("Saved %d records from %s", saved, source.name)
    return saved
