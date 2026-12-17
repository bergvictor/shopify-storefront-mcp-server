from __future__ import annotations

import asyncio
from collections import Counter
import html
import ipaddress
import json
import math
import re
import socket
import statistics
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from shopify_storefront_mcp import __version__

USER_AGENT = f"shopify-storefront-mcp-server/{__version__} victor.berg@vimplement.com"
REQUEST_TIMEOUT = 12.0
MAX_RETRY_AFTER = 3.0
MAX_REDIRECTS = 5
MAX_LIMIT = 100
MAX_PAGE = 50
MAX_SAMPLE_LIMIT = 250
MAX_DESCRIPTION_CHARS = 2000

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain")
_SCHEME_PREFIX_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_HANDLE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}$")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

mcp = MCPServer("shopify-storefront-mcp-server", version=__version__)


class _FetchError(Exception):
    pass


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _num(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _is_non_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_non_public_ip(ip.ipv4_mapped)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    )


def _normalize_store_domain(raw: str) -> str:
    text = raw.strip()
    if not text or any(ch.isspace() for ch in text):
        raise ValueError("Enter a valid Shopify store domain (e.g. allbirds.com).")

    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        ip = None
    if ip is not None:
        return str(ip)

    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError("Only http and https store URLs are supported.")
    elif _SCHEME_PREFIX_RE.match(text):
        raise ValueError("Provide a bare domain or http(s) URL without a custom port.")
    else:
        parsed = urlparse(f"https://{text}")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Enter a valid Shopify store domain (e.g. allbirds.com).") from exc
    if parsed.username or parsed.password or port is not None:
        raise ValueError("Store URLs must not include credentials or a custom port.")

    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise ValueError("Enter a valid Shopify store domain (e.g. allbirds.com).")
    return host


def _assert_public_host(host: str) -> None:
    if not host or host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        raise ValueError(f"Blocked non-public host: {host}.")

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_non_public_ip(literal_ip):
            raise ValueError(f"Blocked non-public IP address: {host}.")
        return

    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError(f"Invalid store domain: {host}.") from exc

    if not _HOST_RE.match(ascii_host):
        raise ValueError(f"Invalid store domain: {host}.")

    try:
        infos = socket.getaddrinfo(ascii_host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve store domain: {host}.") from exc

    if not infos:
        raise ValueError(f"Could not resolve store domain: {host}.")

    for info in infos:
        resolved_ip = ipaddress.ip_address(info[4][0])
        if _is_non_public_ip(resolved_ip):
            raise ValueError(f"Blocked host resolving to non-public IP: {host}.")


def _validate_handle(raw: str) -> str:
    cleaned = raw.strip()
    if not _HANDLE_RE.match(cleaned) or ".." in cleaned:
        raise ValueError("Invalid product_handle.")
    return cleaned


def _strip_html(raw: Any, max_chars: int = MAX_DESCRIPTION_CHARS) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    without_scripts = _SCRIPT_STYLE_RE.sub(" ", raw)
    plain = html.unescape(_TAG_RE.sub(" ", without_scripts))
    cleaned = _WS_RE.sub(" ", plain).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def _parse_tags(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    if isinstance(raw, str):
        return [t.strip() for t in raw.split(",") if t.strip()]
    return []


def _discount_pct(price: float | None, compare_at: float | None) -> float:
    if price is None or compare_at is None or compare_at <= 0 or price < 0 or compare_at <= price:
        return 0.0
    return round(((compare_at - price) / compare_at) * 100.0, 1)


def _normalize_variant(raw: dict[str, Any]) -> dict[str, Any]:
    price = _num(raw.get("price"))
    compare_at = _num(raw.get("compare_at_price"))
    if compare_at is not None and compare_at <= 0:
        compare_at = None
    available = raw.get("available") if isinstance(raw.get("available"), bool) else None
    grams_raw = raw.get("grams")
    grams = grams_raw if isinstance(grams_raw, int) and not isinstance(grams_raw, bool) else None
    sku = (str(raw.get("sku")).strip() if raw.get("sku") is not None else "") or None
    return {
        "id": raw.get("id"),
        "title": raw.get("title") or "",
        "sku": sku,
        "price": round(price, 2) if price is not None and price >= 0 else None,
        "compare_at_price": round(compare_at, 2) if compare_at is not None else None,
        "discount_pct": _discount_pct(price, compare_at),
        "available": available,
        "option1": raw.get("option1"),
        "option2": raw.get("option2"),
        "option3": raw.get("option3"),
        "grams": grams,
    }


def _extract_images(raw: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    images = raw.get("images")
    if isinstance(images, list):
        for img in images:
            if isinstance(img, dict) and isinstance(img.get("src"), str) and img["src"].strip():
                urls.append(img["src"].strip())
    if not urls and isinstance(raw.get("image"), dict):
        src = raw["image"].get("src")
        if isinstance(src, str) and src.strip():
            urls.append(src.strip())
    return urls


def _normalize_product(raw: dict[str, Any], domain: str) -> dict[str, Any]:
    variants = [v for v in (raw.get("variants") or []) if isinstance(v, dict)]
    prices: list[float] = []
    compares: list[float] = []
    discounts: list[float] = []
    avail_flags: list[bool] = []

    for v in variants:
        price = _num(v.get("price"))
        compare_at = _num(v.get("compare_at_price"))
        if price is not None and price >= 0:
            prices.append(round(price, 2))
        if compare_at is not None and compare_at > 0:
            compares.append(round(compare_at, 2))
        discounts.append(_discount_pct(price, compare_at))
        if isinstance(v.get("available"), bool):
            avail_flags.append(v["available"])

    handle = str(raw.get("handle") or "").strip()
    images = _extract_images(raw)
    url = f"https://{domain}/products/{quote(handle, safe='')}" if handle else f"https://{domain}"
    in_stock: bool | None = any(avail_flags) if avail_flags else None

    return {
        "id": raw.get("id"),
        "title": raw.get("title") or "",
        "handle": handle,
        "vendor": raw.get("vendor") or "",
        "product_type": raw.get("product_type") or "",
        "tags": _parse_tags(raw.get("tags")),
        "min_price": min(prices) if prices else None,
        "max_price": max(prices) if prices else None,
        "compare_at_max": max(compares) if compares else None,
        "max_discount_pct": max(discounts) if discounts else 0.0,
        "in_stock": in_stock,
        "variant_count": len(variants),
        "published_at": raw.get("published_at"),
        "updated_at": raw.get("updated_at"),
        "image_url": images[0] if images else None,
        "url": url,
    }


def _client(timeout: float = REQUEST_TIMEOUT) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=timeout,
        follow_redirects=False,
    )


async def _get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, Any] | None,
    domain: str,
) -> httpx.Response:
    for attempt in range(2):
        try:
            resp = await client.get(url, params=params)
        except httpx.TimeoutException as exc:
            raise _FetchError(f"Request to {domain} timed out after {int(REQUEST_TIMEOUT)}s.") from exc
        except httpx.RequestError as exc:
            raise _FetchError(f"Network error contacting {domain} ({type(exc).__name__}).") from exc
        if resp.status_code == 429 and attempt == 0:
            retry_after = _num(resp.headers.get("retry-after"))
            delay = min(MAX_RETRY_AFTER, retry_after) if retry_after and retry_after > 0 else 0.5
            await asyncio.sleep(delay)
            continue
        return resp
    raise _FetchError(f"{domain} rate-limited the request (HTTP 429). Try again shortly.")


async def _prepare_domain(raw: str) -> str:
    domain = _normalize_store_domain(raw)
    await asyncio.to_thread(_assert_public_host, domain)
    return domain


async def _fetch_json(
    client: httpx.AsyncClient,
    domain: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    not_found_msg: str | None = None,
) -> Any:
    url = f"https://{domain}{path}"
    query_params = params
    verified_hosts = {domain}

    for _ in range(MAX_REDIRECTS + 1):
        resp = await _get_with_retry(client, url, query_params, domain)
        if resp.status_code in _REDIRECT_STATUSES and "location" in resp.headers:
            next_url = urljoin(str(resp.request.url), resp.headers["location"])
            parsed = urlparse(next_url)
            if parsed.scheme.lower() not in ("http", "https"):
                raise _FetchError("Blocked redirect to unsupported URL scheme.")
            try:
                port = parsed.port
            except ValueError as exc:
                raise _FetchError("Blocked redirect to invalid host.") from exc
            if parsed.username or parsed.password or port is not None:
                raise _FetchError("Blocked redirect containing credentials or a custom port.")
            next_host = (parsed.hostname or "").rstrip(".").lower()
            if next_host not in verified_hosts:
                try:
                    await asyncio.to_thread(_assert_public_host, next_host)
                except ValueError as exc:
                    raise _FetchError(str(exc)) from exc
                verified_hosts.add(next_host)
            next_path = parsed.path.rstrip("/").lower()
            if next_path in ("/password", "/checkpoint"):
                raise _FetchError(f"{domain} is password-protected or requires verification.")
            url = next_url
            query_params = None
            continue

        if resp.status_code in (401, 403):
            raise _FetchError(
                f"Access denied by {domain} (HTTP {resp.status_code}); "
                "the storefront may be password-protected or block automated JSON requests."
            )
        if resp.status_code == 404:
            raise _FetchError(
                not_found_msg
                or f"Endpoint {path} not found on {domain} (HTTP 404); the site may not be a public Shopify store."
            )
        if resp.status_code == 429:
            retry_after = _num(resp.headers.get("retry-after"))
            hint = f" (retry after {int(math.ceil(retry_after))}s)" if retry_after and retry_after > 0 else ""
            raise _FetchError(f"{domain} rate-limited the request (HTTP 429){hint}. Try again shortly.")
        if resp.status_code >= 400:
            raise _FetchError(f"{domain} returned HTTP {resp.status_code}.")

        try:
            return resp.json()
        except ValueError as exc:
            raise _FetchError(
                f"{domain} did not return valid Shopify JSON "
                "(it may be non-Shopify, password-protected, or behind a block page)."
            ) from exc

    raise _FetchError(f"Too many redirects while contacting {domain}.")


def _format_top_counts(counter: Counter[str], limit: int = 10) -> list[dict[str, Any]]:
    return [{"name": name, "count": count} for name, count in counter.most_common(limit)]


@mcp.tool(annotations=READ_ONLY)
async def list_store_products(
    store_domain: str,
    limit: int = 30,
    page: int = 1,
    vendor: str = "",
    product_type: str = "",
    in_stock_only: bool = False,
) -> str:
    """List products from a public Shopify store's /products.json endpoint with optional filters."""
    try:
        domain = await _prepare_domain(store_domain)
    except ValueError as exc:
        return _json({"error": str(exc)})

    cap = _clamp(limit, 1, MAX_LIMIT)
    page_num = _clamp(page, 1, MAX_PAGE)

    async with _client() as client:
        try:
            payload = await _fetch_json(client, domain, "/products.json", params={"limit": cap, "page": page_num})
        except _FetchError as exc:
            return _json({"error": str(exc)})

    raw_products = payload.get("products") if isinstance(payload, dict) else None
    if not isinstance(raw_products, list):
        return _json({"error": f"{domain} returned an unexpected /products.json payload."})

    vendor_q = vendor.strip().lower()
    type_q = product_type.strip().lower()
    products: list[dict[str, Any]] = []
    for raw in raw_products:
        if not isinstance(raw, dict):
            continue
        rec = _normalize_product(raw, domain)
        if vendor_q and vendor_q not in rec["vendor"].lower():
            continue
        if type_q and type_q not in rec["product_type"].lower():
            continue
        if in_stock_only and rec["in_stock"] is not True:
            continue
        products.append(rec)

    return _json({
        "store": domain,
        "page": page_num,
        "count": len(products),
        "products": products,
    })


@mcp.tool(annotations=READ_ONLY)
async def get_product_details(store_domain: str, product_handle: str) -> str:
    """Fetch full product metadata, plain-text description, images, and variants for a Shopify product handle.

    Note: Shopify's /products/<handle>.json endpoint often omits variant-level `available`,
    in which case `available` and `in_stock` are returned as null.
    """
    try:
        handle = _validate_handle(product_handle)
        domain = await _prepare_domain(store_domain)
    except ValueError as exc:
        return _json({"error": str(exc)})

    path = f"/products/{quote(handle, safe='')}.json"
    async with _client() as client:
        try:
            payload = await _fetch_json(
                client,
                domain,
                path,
                not_found_msg=f"Product '{handle}' not found on {domain} (HTTP 404).",
            )
        except _FetchError as exc:
            return _json({"error": str(exc)})

    raw = payload.get("product") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return _json({"error": f"{domain} returned an unexpected product payload for '{handle}'."})

    record = _normalize_product(raw, domain)
    record.update({
        "created_at": raw.get("created_at"),
        "description": _strip_html(raw.get("body_html")),
        "images": _extract_images(raw),
        "variants": [_normalize_variant(v) for v in (raw.get("variants") or []) if isinstance(v, dict)],
    })
    return _json({"store": domain, "product": record})


@mcp.tool(annotations=READ_ONLY)
async def list_store_collections(store_domain: str, limit: int = 30) -> str:
    """List public collections from a Shopify store's /collections.json endpoint."""
    try:
        domain = await _prepare_domain(store_domain)
    except ValueError as exc:
        return _json({"error": str(exc)})

    cap = _clamp(limit, 1, MAX_LIMIT)
    async with _client() as client:
        try:
            payload = await _fetch_json(client, domain, "/collections.json", params={"limit": cap})
        except _FetchError as exc:
            return _json({"error": str(exc)})

    raw_collections = payload.get("collections") if isinstance(payload, dict) else None
    if not isinstance(raw_collections, list):
        return _json({"error": f"{domain} returned an unexpected /collections.json payload."})

    collections: list[dict[str, Any]] = []
    for raw in raw_collections:
        if not isinstance(raw, dict):
            continue
        handle = str(raw.get("handle") or "").strip()
        count_raw = raw.get("products_count")
        products_count = count_raw if isinstance(count_raw, int) and not isinstance(count_raw, bool) else None
        collections.append({
            "id": raw.get("id"),
            "title": raw.get("title") or "",
            "handle": handle,
            "products_count": products_count,
            "updated_at": raw.get("updated_at"),
            "url": f"https://{domain}/collections/{quote(handle, safe='')}" if handle else f"https://{domain}",
        })

    return _json({
        "store": domain,
        "count": len(collections),
        "collections": collections,
    })


@mcp.tool(annotations=READ_ONLY)
async def analyze_store_catalog(store_domain: str, sample_limit: int = 100) -> str:
    """Sample a public Shopify store's catalog and return pricing, discount, stock, vendor, and type summary stats."""
    try:
        domain = await _prepare_domain(store_domain)
    except ValueError as exc:
        return _json({"error": str(exc)})

    cap = _clamp(sample_limit, 1, MAX_SAMPLE_LIMIT)

    async def fetch_meta(client: httpx.AsyncClient) -> dict[str, Any] | None:
        try:
            data = await _fetch_json(client, domain, "/meta.json")
        except _FetchError:
            return None
        return data if isinstance(data, dict) else None

    async with _client() as client:
        products_res, meta = await asyncio.gather(
            _fetch_json(client, domain, "/products.json", params={"limit": cap}),
            fetch_meta(client),
            return_exceptions=True,
        )
        if isinstance(products_res, BaseException):
            if isinstance(products_res, _FetchError):
                return _json({"error": str(products_res)})
            raise products_res
        payload = products_res
        if isinstance(meta, Exception):
            meta = None
        elif isinstance(meta, BaseException):
            raise meta

    raw_products = payload.get("products") if isinstance(payload, dict) else None
    if not isinstance(raw_products, list):
        return _json({"error": f"{domain} returned an unexpected /products.json payload."})

    products = [_normalize_product(raw, domain) for raw in raw_products if isinstance(raw, dict)]
    prices = [p["min_price"] for p in products if p["min_price"] is not None]
    discounts = [p["max_discount_pct"] for p in products if p["max_discount_pct"] > 0]
    in_stock_count = sum(1 for p in products if p["in_stock"] is True)

    vendors = Counter(p["vendor"].strip() for p in products if p["vendor"].strip())
    types = Counter(p["product_type"].strip() for p in products if p["product_type"].strip())

    warnings: list[str] = []
    if meta is None:
        warnings.append("Store metadata (/meta.json) was unavailable; name, currency, and country omitted.")
    if len(products) >= cap:
        warnings.append(f"Sample reached limit of {cap} products; store catalog may contain more.")

    return _json({
        "store": domain,
        "is_shopify_verified": True,
        "store_name": (meta.get("name") or None) if meta else None,
        "currency": (meta.get("currency") or None) if meta else None,
        "country": (meta.get("country") or None) if meta else None,
        "total_sampled": len(products),
        "in_stock_count": in_stock_count,
        "on_sale_count": len(discounts),
        "price_min": round(min(prices), 2) if prices else None,
        "price_median": round(statistics.median(prices), 2) if prices else None,
        "price_max": round(max(prices), 2) if prices else None,
        "avg_discount_pct": round(sum(discounts) / len(discounts), 1) if discounts else 0.0,
        "top_vendors": _format_top_counts(vendors),
        "top_product_types": _format_top_counts(types),
        "warnings": warnings,
    })


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
