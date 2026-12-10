# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 0.1.x   | :white_check_mark: |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security-sensitive reports.

Email **112492415+jian-hong@users.noreply.github.com** with:

1. A description of the issue and potential impact
2. Steps to reproduce (proof of concept if available)
3. Affected versions or commit SHAs

You should receive an acknowledgment within 5 business days. We will coordinate
fix timing and disclosure with you.

## Scope Notes

RouteVault is a **local proxy**. Threats we care about most include:

- Accidental API key exfiltration (egress gate bypass, logging leaks)
- Vault passphrase or ciphertext tampering
- SQLite audit/ledger tampering that hides spend

Out of scope: vulnerabilities in upstream provider APIs (OpenAI, Anthropic, Groq).