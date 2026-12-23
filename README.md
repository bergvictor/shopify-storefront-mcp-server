# shopify-storefront-mcp-server

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![MCP Registry](https://img.shields.io/badge/MCP%20Registry-io.github.bergvictor%2Fshopify--storefront--mcp--server-blue)](https://registry.modelcontextprotocol.io/v0/servers?search=shopify-storefront-mcp-server)
[![CI](https://github.com/bergvictor/shopify-storefront-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/bergvictor/shopify-storefront-mcp-server/actions/workflows/ci.yml)

Standalone, MIT-licensed Model Context Protocol (MCP) server for inspecting public Shopify storefront catalogs over `stdio`. No API keys, OAuth tokens, or store accounts are required.

All tools are strictly read-only and query standard public Shopify JSON endpoints (`/products.json`, `/products/<handle>.json`, `/collections.json`, and `/meta.json`).

## Tools

| Tool | Parameters | Defaults | Purpose |
| --- | --- | --- | --- |
| `list_store_products` | `store_domain`, `limit`, `page`, `vendor`, `product_type`, `in_stock_only` | required, `30`, `1`, `""`, `""`, `False` | Fetch paginated products with min/max pricing, compare-at discount %, stock status, tags, and optional filtering |
| `get_product_details` | `store_domain`, `product_handle` | required, required | Fetch full product metadata, plain-text description, image URLs, and variant-level pricing/SKUs/availability |
| `list_store_collections` | `store_domain`, `limit` | required, `30` | List public store collections with product counts, handles, update timestamps, and URLs |
| `analyze_store_catalog` | `store_domain`, `sample_limit` | required, `100` | Sample up to 250 products plus optional `/meta.json` for price stats, discount averages, stock counts, and top vendors/types |

`limit` is clamped to `1..100` (`page` `1..50`) and `sample_limit` is clamped to `1..250`. Note that Shopify's `/products/<handle>.json` endpoint often omits variant-level `available`, so `get_product_details` returns `null` for `available` and `in_stock` in that case. Requests use a 12-second timeout and perform a single polite retry on HTTP `429` honoring `Retry-After` (capped at 3 seconds).

## Local `stdio` vs Hosted Price/Stock Monitoring & Bulk Scale

Use this free MIT server for ad-hoc catalog checks inside Claude or Cursor. When you need daily multi-store schedules, saved price/discount/stockout diff history, bulk CSV/JSON datasets across thousands of SKUs, or Slack/Sheets/n8n alerts without managing `429` retries:

| Option | Pricing | What You Get |
| --- | --- | --- |
| **Zero-Install Remote MCP & x402 (Base USDC)** | `$0` MCP preview · `$0.01/call` Base USDC (`eip155:8453`, zero API key) | Streamable HTTP MCP at [vimplement-tools.pages.dev/api/mcp](https://vimplement-tools.pages.dev/api/mcp) · Pay-per-call bulk JSON: [`/api/x402/shopify`](https://vimplement-tools.pages.dev/api/x402/shopify) (`$0.01`, up to 100 products) · [x402 Docs](https://vimplement-tools.pages.dev/x402/) · [`/.well-known/x402`](https://vimplement-tools.pages.dev/.well-known/x402) |
| **StoreWatch (No-Code Monitor)** | Free for 2 stores | [Multi-currency Shopify price, discount & stockout diffs](https://storewatch-app.pages.dev/) + [1-click Chrome Extension](https://storewatch-app.pages.dev/chrome-extension/) |
| **Hosted Apify Shopify Scraper** | `$1 / 1,000` products (`$5/mo` free credit, `$0` idle) | [Bulk multi-store CSV/JSON, `onSaleOnly`/`inStockOnly` pre-billing filters, schedules & n8n/MCP](https://apify.com/vimplement/shopify-store-product-catalog-monitor) |
| **Done-For-You 48h Async Setup** | `$299` flat (`$0` retainer) | [Competitor price & stockout pipeline wired into Slack, Sheets, HubSpot, or n8n in 48h](https://vimplement-tools.pages.dev/dfy-setup/?preset=shopify) |

### Zero-Install Remote MCP & x402 Base USDC Pay-Per-Call

Skip local `uvx`/Python installs by connecting directly to the hosted Streamable HTTP MCP server (zero API key required):

```bash
claude mcp add --transport http vimplement-live https://vimplement-tools.pages.dev/api/mcp
```

Cursor / Claude Desktop `mcp.json`: `{"mcpServers": {"vimplement-live": {"url": "https://vimplement-tools.pages.dev/api/mcp"}}}`

For direct pay-per-call bulk JSON on Base Mainnet USDC (`eip155:8453`, zero accounts or API keys): [`/api/x402/shopify`](https://vimplement-tools.pages.dev/api/x402/shopify) (`$0.01`, up to 100 products) — see [x402 Docs](https://vimplement-tools.pages.dev/x402/) and [`/.well-known/x402`](https://vimplement-tools.pages.dev/.well-known/x402).

## Installation

Run directly with `uvx`:

```bash
uvx --from git+https://github.com/bergvictor/shopify-storefront-mcp-server shopify-storefront-mcp
```

Or install with `pip` inside a virtual environment (Python 3.10+):

```bash
python -m venv .venv
.venv/bin/pip install git+https://github.com/bergvictor/shopify-storefront-mcp-server.git
```

Or run with Docker:

```bash
docker run -i --rm ghcr.io/bergvictor/shopify-storefront-mcp-server:0.1.0
```

## Client Configuration

### Claude Desktop

Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "shopify-storefront": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/bergvictor/shopify-storefront-mcp-server", "shopify-storefront-mcp"]
    }
  }
}
```

### Cursor

Add to `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global):

```json
{
  "mcpServers": {
    "shopify-storefront": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/bergvictor/shopify-storefront-mcp-server", "shopify-storefront-mcp"]
    }
  }
}
```

### Docker (Claude Desktop / Cursor)

```json
{
  "mcpServers": {
    "shopify-storefront": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "ghcr.io/bergvictor/shopify-storefront-mcp-server:0.1.0"]
    }
  }
}
```

## Security and Read-Only Scope

- **Read-only only:** No authentication, cart, checkout, or write requests. Does not bypass password-protected stores, CAPTCHAs, or bot walls.
- **SSRF protection:** Rejects non-`http(s)` schemes, credentials, custom ports, `localhost`, `.local`/`.internal` hostnames, raw non-public IP literals (private, loopback, link-local, reserved, multicast, unspecified), and domains resolving to non-public IPs. Redirect targets are checked hop-by-hop against the same guard.
- **Input validation:** Product handles are restricted to `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}$` with `..` rejected.

See [SECURITY.md](SECURITY.md) for vulnerability reporting.

## Development

```bash
git clone https://github.com/bergvictor/shopify-storefront-mcp-server.git
cd shopify-storefront-mcp-server
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v
```

## Related Tools & Guides

- Automated multi-store price, discount & stockout alerts (2 stores free): [storewatch-app.pages.dev](https://storewatch-app.pages.dev/)
- 1-click Shopify price & stock Chrome Extension companion: [storewatch-app.pages.dev/chrome-extension](https://storewatch-app.pages.dev/chrome-extension/)
- Live browser checker: [vimplement-tools.pages.dev/shopify-inspector](https://vimplement-tools.pages.dev/shopify-inspector/)
- Guide — Monitor competitor Shopify prices, discounts & stockouts in Python & n8n: [vimplement-tools.pages.dev/guides/shopify-competitor-price-stock-monitor-python-n8n](https://vimplement-tools.pages.dev/guides/shopify-competitor-price-stock-monitor-python-n8n/)
- Hosted Apify API (delta monitoring, scheduling, webhooks, datasets): [apify.com/vimplement/shopify-store-product-catalog-monitor](https://apify.com/vimplement/shopify-store-product-catalog-monitor)
- Done-for-you 48h async pipeline setup ($299 flat): [vimplement-tools.pages.dev/dfy-setup/?preset=shopify](https://vimplement-tools.pages.dev/dfy-setup/?preset=shopify)
- Full 22-tool hosted MCP toolkit: [github.com/bergvictor/vimplement-mcp-toolkit](https://github.com/bergvictor/vimplement-mcp-toolkit)

## License

[MIT](LICENSE)
