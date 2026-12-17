from __future__ import annotations

import asyncio
import json
import socket
from typing import Callable

import httpx
import pytest

from shopify_storefront_mcp import server

PRODUCT_KEYS = {
    "id",
    "title",
    "handle",
    "vendor",
    "product_type",
    "tags",
    "min_price",
    "max_price",
    "compare_at_max",
    "max_discount_pct",
    "in_stock",
    "variant_count",
    "published_at",
    "updated_at",
    "image_url",
    "url",
}


def _patch_network(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    resolved_ip: str = "23.227.38.65",
) -> None:
    def fake_getaddrinfo(host: str, port: int, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolved_ip, port))]

    def fake_client(timeout: float = server.REQUEST_TIMEOUT) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            headers={"User-Agent": server.USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
            follow_redirects=False,
        )

    monkeypatch.setattr(server.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(server, "_client", fake_client)


def test_list_store_products_normalization_and_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_ua: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_ua.append(req.headers["user-agent"])
        assert req.url.host == "allbirds.com"
        assert req.url.path == "/products.json"
        return httpx.Response(
            200,
            json={
                "products": [
                    {
                        "id": 101,
                        "title": "Wool Runner",
                        "handle": "wool-runner",
                        "vendor": "Allbirds",
                        "product_type": "Shoes",
                        "tags": ["wool", "runner"],
                        "published_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-06-01T00:00:00Z",
                        "images": [{"src": "https://cdn.example.com/1.jpg"}],
                        "variants": [
                            {"id": 1, "price": "98.00", "compare_at_price": "120.00", "available": True},
                            {"id": 2, "price": "105.00", "compare_at_price": None, "available": False},
                        ],
                    },
                    {
                        "id": 102,
                        "title": "Sold Out Socks",
                        "handle": "sold-out-socks",
                        "vendor": "PartnerCo",
                        "product_type": "Accessories",
                        "tags": "socks, warm",
                        "variants": [{"id": 3, "price": "16.00", "available": False}],
                    },
                ]
            },
        )

    _patch_network(monkeypatch, handler)
    res = json.loads(asyncio.run(server.list_store_products("https://Allbirds.com/collections/all")))
    assert seen_ua == [server.USER_AGENT]
    assert res["store"] == "allbirds.com"
    assert res["page"] == 1
    assert res["count"] == 2

    first = res["products"][0]
    assert set(first.keys()) == PRODUCT_KEYS
    assert first["min_price"] == 98.0
    assert first["max_price"] == 105.0
    assert first["compare_at_max"] == 120.0
    assert first["max_discount_pct"] == 18.3
    assert first["in_stock"] is True
    assert first["variant_count"] == 2
    assert first["image_url"] == "https://cdn.example.com/1.jpg"
    assert first["url"] == "https://allbirds.com/products/wool-runner"
    assert res["products"][1]["tags"] == ["socks", "warm"]

    filtered = json.loads(
        asyncio.run(server.list_store_products("allbirds.com", vendor="allbirds", product_type="shoe", in_stock_only=True))
    )
    assert [p["handle"] for p in filtered["products"]] == ["wool-runner"]

    empty = json.loads(asyncio.run(server.list_store_products("allbirds.com", vendor="partner", in_stock_only=True)))
    assert empty["count"] == 0


def test_get_product_details_variants_and_html_stripping(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/products/wool-runner.json"
        return httpx.Response(
            200,
            json={
                "product": {
                    "id": 101,
                    "title": "Wool Runner",
                    "handle": "wool-runner",
                    "vendor": "Allbirds",
                    "product_type": "Shoes",
                    "tags": "merino, everyday",
                    "created_at": "2025-12-01T00:00:00Z",
                    "published_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-06-01T00:00:00Z",
                    "body_html": "<p>Soft &amp; <b>cozy</b><script>alert(1)</script></p><p>5 &lt; 10</p>",
                    "images": [
                        {"src": "https://cdn.example.com/a.jpg"},
                        {"src": "https://cdn.example.com/b.jpg"},
                    ],
                    "variants": [
                        {
                            "id": 10,
                            "title": "10 / Black",
                            "sku": " WR-10-BLK ",
                            "price": "80.00",
                            "compare_at_price": "100.00",
                            "available": True,
                            "option1": "10",
                            "option2": "Black",
                            "option3": None,
                            "grams": 280,
                        }
                    ],
                }
            },
        )

    _patch_network(monkeypatch, handler)
    res = json.loads(asyncio.run(server.get_product_details("allbirds.com", "wool-runner")))
    p = res["product"]
    assert p["description"] == "Soft & cozy 5 < 10"
    assert p["tags"] == ["merino", "everyday"]
    assert p["images"] == ["https://cdn.example.com/a.jpg", "https://cdn.example.com/b.jpg"]
    assert p["created_at"] == "2025-12-01T00:00:00Z"
    assert p["variants"] == [
        {
            "id": 10,
            "title": "10 / Black",
            "sku": "WR-10-BLK",
            "price": 80.0,
            "compare_at_price": 100.0,
            "discount_pct": 20.0,
            "available": True,
            "option1": "10",
            "option2": "Black",
            "option3": None,
            "grams": 280,
        }
    ]

    # When /products/<handle>.json omits variant `available`, in_stock stays None.
    no_avail = server._normalize_product({"id": 1, "handle": "x", "variants": [{"price": "10"}]}, "allbirds.com")
    assert no_avail["in_stock"] is None


def test_list_store_collections_and_limit_clamping(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_limits: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_limits.append(req.url.params["limit"])
        return httpx.Response(
            200,
            json={
                "collections": [
                    {
                        "id": 1,
                        "title": "Best Sellers",
                        "handle": "best-sellers",
                        "products_count": 42,
                        "updated_at": "2026-05-01T00:00:00Z",
                    }
                ]
            },
        )

    _patch_network(monkeypatch, handler)
    high = json.loads(asyncio.run(server.list_store_collections("shop.example.com", limit=500)))
    low = json.loads(asyncio.run(server.list_store_collections("shop.example.com", limit=-3)))
    assert seen_limits == ["100", "1"]
    assert high["count"] == 1
    assert low["collections"][0] == {
        "id": 1,
        "title": "Best Sellers",
        "handle": "best-sellers",
        "products_count": 42,
        "updated_at": "2026-05-01T00:00:00Z",
        "url": "https://shop.example.com/collections/best-sellers",
    }


def test_analyze_store_catalog_stats_and_meta_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/meta.json":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "products": [
                    {"id": 1, "handle": "a", "vendor": "V1", "product_type": "Shoes", "variants": [{"price": "50", "compare_at_price": "100", "available": True}]},
                    {"id": 2, "handle": "b", "vendor": "V1", "product_type": "Shoes", "variants": [{"price": "100", "available": True}]},
                    {"id": 3, "handle": "c", "vendor": "V2", "product_type": "Hats", "variants": [{"price": "75", "compare_at_price": "100", "available": False}]},
                ]
            },
        )

    _patch_network(monkeypatch, handler)
    res = json.loads(asyncio.run(server.analyze_store_catalog("shop.example.com", sample_limit=999)))
    assert res["is_shopify_verified"] is True
    assert res["store_name"] is None
    assert res["currency"] is None
    assert res["country"] is None
    assert res["total_sampled"] == 3
    assert res["in_stock_count"] == 2
    assert res["on_sale_count"] == 2
    assert res["price_min"] == 50.0
    assert res["price_median"] == 75.0
    assert res["price_max"] == 100.0
    assert res["avg_discount_pct"] == 37.5
    assert res["top_vendors"] == [{"name": "V1", "count": 2}, {"name": "V2", "count": 1}]
    assert res["top_product_types"] == [{"name": "Shoes", "count": 2}, {"name": "Hats", "count": 1}]
    assert any("meta.json" in w for w in res["warnings"])

    def handler_with_meta(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/meta.json":
            return httpx.Response(200, json={"name": "Demo Shop", "currency": "USD", "country": "US"})
        return httpx.Response(200, json={"products": []})

    _patch_network(monkeypatch, handler_with_meta)
    empty = json.loads(asyncio.run(server.analyze_store_catalog("shop.example.com")))
    assert empty["store_name"] == "Demo Shop"
    assert empty["currency"] == "USD"
    assert empty["country"] == "US"
    assert empty["price_min"] is None
    assert empty["avg_discount_pct"] == 0.0


@pytest.mark.parametrize(
    "bad_target",
    [
        "localhost",
        "http://localhost/products.json",
        "sub.localhost",
        "127.0.0.1",
        "http://127.0.0.1",
        "169.254.169.254",
        "10.0.0.1",
        "172.16.5.4",
        "192.168.1.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "http://[::1]",
        "::ffff:127.0.0.1",
        "store.local",
        "admin.internal",
        "ftp://allbirds.com",
        "file:///etc/passwd",
        "allbirds.com:8080",
        "https://user:pass@allbirds.com",
        "metadata",
    ],
)
def test_ssrf_blocks_non_public_targets(bad_target: str) -> None:
    res = json.loads(asyncio.run(server.list_store_products(bad_target)))
    assert "error" in res


def test_ssrf_blocks_dns_private_and_private_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler_ok(req: httpx.Request) -> httpx.Response:
        raise AssertionError("Should not send HTTP request to private DNS target")

    _patch_network(monkeypatch, handler_ok, resolved_ip="10.0.0.42")
    blocked_dns = json.loads(asyncio.run(server.list_store_products("rebind.example.com")))
    assert "non-public" in blocked_dns["error"].lower()

    def handler_redirect(req: httpx.Request) -> httpx.Response:
        if req.url.host == "shop.example.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        raise AssertionError("Should not follow redirect to link-local IP")

    _patch_network(monkeypatch, handler_redirect, resolved_ip="23.227.38.65")
    blocked_redir = json.loads(asyncio.run(server.list_store_products("shop.example.com")))
    assert "non-public" in blocked_redir["error"].lower()


def test_safe_public_redirect_and_password_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "allbirds.com":
            return httpx.Response(301, headers={"Location": "https://www.allbirds.com/products.json?limit=5&page=1"})
        if req.url.host == "www.allbirds.com":
            return httpx.Response(200, json={"products": [{"id": 7, "title": "Tree Runner", "handle": "tree-runner", "variants": []}]})
        if req.url.host == "locked.example.com":
            return httpx.Response(302, headers={"Location": "/password"})
        return httpx.Response(404)

    _patch_network(monkeypatch, handler)
    ok = json.loads(asyncio.run(server.list_store_products("allbirds.com", limit=5)))
    assert ok["count"] == 1
    assert ok["products"][0]["handle"] == "tree-runner"

    locked = json.loads(asyncio.run(server.list_store_products("locked.example.com")))
    assert "password-protected" in locked["error"].lower()


@pytest.mark.parametrize(
    "bad_handle",
    ["", "  ", "../etc/passwd", "foo/bar", "foo..bar", "handle?x=1", "handle with space", "-leading-dash"],
)
def test_product_handle_rejects_traversal_and_invalid(monkeypatch: pytest.MonkeyPatch, bad_handle: str) -> None:
    _patch_network(monkeypatch, lambda req: (_ for _ in ()).throw(AssertionError("no request")))
    res = json.loads(asyncio.run(server.get_product_details("allbirds.com", bad_handle)))
    assert "error" in res


def test_http_404_403_and_429_single_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(server.asyncio, "sleep", fake_sleep)

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        if req.url.host == "notshopify.example.com":
            return httpx.Response(404)
        if req.url.host == "blocked.example.com":
            return httpx.Response(403)
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "99"})
        return httpx.Response(200, json={"products": [{"id": 1, "title": "Ok", "handle": "ok", "variants": []}]})

    _patch_network(monkeypatch, handler)
    assert "404" in json.loads(asyncio.run(server.list_store_products("notshopify.example.com")))["error"]
    assert "403" in json.loads(asyncio.run(server.list_store_products("blocked.example.com")))["error"]

    retried = json.loads(asyncio.run(server.list_store_products("retry.example.com")))
    assert calls == 2
    assert slept == [server.MAX_RETRY_AFTER]
    assert retried["count"] == 1


def test_products_limit_and_page_clamping(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.params["limit"], req.url.params["page"]))
        return httpx.Response(200, json={"products": []})

    _patch_network(monkeypatch, handler)
    asyncio.run(server.list_store_products("shop.example.com", limit=999, page=999))
    asyncio.run(server.list_store_products("shop.example.com", limit=0, page=-2))
    assert seen == [("100", "50"), ("1", "1")]
