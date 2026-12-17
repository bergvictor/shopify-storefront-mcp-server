# Security Policy

## Supported Versions

| Version | Supported |
| ------- | --------- |
| 0.1.x   | Yes       |

## Scope and Protections

This server only performs read-only HTTP GET requests to public Shopify storefront JSON endpoints (`/products.json`, `/products/<handle>.json`, `/collections.json`, and `/meta.json`). It requires no API keys or credentials, performs no checkout or write operations, and does not bypass password walls, CAPTCHAs, or bot protection.

- **SSRF protection:** Store inputs must use `http`/`https` (or a bare domain) with no credentials or custom ports. Hostnames matching `localhost`, `.localhost`, `.local`, `.internal`, or `.localdomain`, raw IP literals in private/loopback/link-local/reserved/multicast/unspecified/non-global ranges, and domains whose DNS resolution returns any non-public IP address are rejected. Redirects are validated hop-by-hop against the same guard.
- **Path validation:** Product handles are validated against `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}$` and reject `..` before building request URLs.

## Reporting a Vulnerability

If you discover a security vulnerability, please email victor.berg@vimplement.com with reproduction details instead of opening a public issue. Reports are acknowledged within 48 hours.
