# Phase 10 – Omega One webhooks

Omega One tells us when a document changes, so a status or a received purchase invoice shows within a minute instead of at the next poll. The provider's documents are kept locally in `asp/omega-one/` (not committed): `Omega_One_Sales_Integration_API.md` (v1.6, section 7 and 7.6) and the OpenAPI file. Polling stays as the backstop (see [Phase 6](phase-6-einvoicing-pint-ae.md) and the architecture doc).

## How it works
- A notice is a short signed call: `X-Omega-Event`, `X-Omega-Delivery`, `X-Omega-Timestamp` and `X-Omega-Signature` (`sha256=` plus the hex HMAC-SHA256 of `<timestamp>.<raw body>` with the webhook's signing secret). The body names the record (`id`, `type`, `reference`, `url`) and carries no more than that.
- Events: `document.sent`, `document.failed`, `document.einvoice` (comes with either document event), `purchase_invoice.received` and `webhook.test`.
- Omega One retries for 24 hours; **410 Gone** stops the retries at once. The answer must be 2xx within 15 seconds.
- The key registers its own webhook with `POST /webhooks` (scope `webhooks:manage`). The `signingSecret` is shown **once**. At most 3 active webhooks a client. A new host needs Omega to open it first (422 `HOST_NOT_OPEN`).

## Design
- A `document.*` notice finds the log by `provider_reference` (`sales-invoices/{id}` or `credit-notes/{id}`, from `type` and `id`) and runs the existing `poll_log`, so the status logic stays in `map_status`. No log: ignore it with a 2xx.
- `purchase_invoice.received` runs the existing `inbound.receive(company)`, which skips what is logged.
- Both are idempotent, so a repeated delivery does no harm; a short cache entry on `X-Omega-Delivery` only saves the work.
- Each company row has its own key and so its own webhook and secret. The URL carries the row name, so the receiver finds the secret before it checks the signature.

## To build
- [x] **Settings:** `webhook_secret` (Password) and a read-only webhook URL (filled by the form script) on UAE E-Invoice Company Setting, shown for Omega One only; a "Register Webhook" button. A secret pasted in by hand must work too, for a key without `webhooks:manage` whose webhook Omega staff made
- [x] **Receiver** (`asp_clients/omega_one_webhook.py`): a guest-allowed method that reads the raw body, checks the signature in constant time and a timestamp within 5 minutes, answers 2xx at once and queues the work. 410 when the row is disabled or no longer Omega One. Never logs the secret
- [x] **Registration:** `GET /webhooks` first; reuse a webhook with our URL by `rotate-secret` instead of adding another (the secret is shown once); otherwise `POST /webhooks` with `document.sent`, `document.failed` and `purchase_invoice.received`. Store `signingSecret` encrypted, then `POST /webhooks/{id}/test` and show the result. `HOST_NOT_OPEN` reads "ask Omega to open <host>"; a 403 reads "the key needs the `webhooks:manage` scope". An optional hook on `ASPClient` (`register_webhook(url)`) keeps the settings code free of Omega One
- [x] **Docs:** the configuration doc (the scope, public HTTPS, the host Omega opens, the URL), the architecture doc (it says "webhooks are not used") and the user guide

## Tests
- [x] Signature (written, not run): valid, wrong secret, stale timestamp, tampered body
- [ ] Each event queues the right job; an unknown document, a repeated delivery and a disabled row (410)
- [x] Registration: new, reused by rotating the secret, `HOST_NOT_OPEN` (written, not run); a lost secret is not tested
- [ ] The existing Omega One tests error in setUp on `uae-test.localhost` (a Customer Group fixture, also without these changes): fix that first so the new tests can run

## Risks and open points
- The site must be reachable over public HTTPS; a development or sandbox site stays on polling.
- Omega must open our host, and existing keys need `webhooks:manage` added.
- Omega's `documents` setting defaults to the documents our own key made, which is what we want.
- A webhook that cannot reach us for more than 24 hours loses its notices; the scheduler's poll covers it.
- Decide: register on a button (preferred) or on save; and whether to build this on its own branch (preferred, as it adds a public endpoint).

**Not yet run:** the tests were written but not run, because the bench environment uses Python 3.10 and this Frappe needs 3.11+. Run them, and press Register Webhook against Omega One's sandbox, before relying on this.
