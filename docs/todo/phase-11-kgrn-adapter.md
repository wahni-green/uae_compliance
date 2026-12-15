# Phase 11 – KGRN ASP adapter

A fourth provider next to Microvista, ClearTax and Omega One, behind the same `ASPClient` interface (see [Phase 6](phase-6-einvoicing-pint-ae.md) and the architecture doc). The provider's documents are kept locally in `asp/kgrn/` (not committed): `README.md`, `AR Integration/KGRN-Outbound-API-v2.md`, `AP Integration/KGRN-AP-Delivery-v2.md`, the field references, the code lists and sample requests.

**Status: built** (branch `feat/kgrn-adapter`, PR 39): the mapper, `submit`, `get_status` (KGRN's JSON invoice report), `validate_credentials` (whoami), the registration check on saving the settings, the inbound receiver, the settings and the docs. Tested on KGRN UAT for an invoice, a credit note, a deemed supply and an export (all Cleared); not tested: 429 and timeout answers. `fetch_inbound` returns nothing, as KGRN has no call to list received invoices (question 7). Not yet confirmed with KGRN: whether its `financialyear` is the calendar year of the issue date.

## How KGRN works
- **Format:** KGRN takes the invoice as JSON in the UAE PINT V2.0 structure: 217 nested fields with fixed names. It builds the UBL XML itself, validates it, and sends it to its Peppol Access Point. It does not take our XML, so the adapter uses `OutgoingDocument.model`. Our own builder and validators still run first.
- **Send:** `POST /api/v2/external/outbound/invoice` on `uat.kgrnaudit.com` or `live.kgrnaudit.com`. One invoice, or `{"invoices": [...]}` for up to 200.
- **Authentication:** one API token per entity, `Authorization: Bearer kgrn_out_…`. A wrong token answers 401 (`MISSING_TOKEN`, `TOKEN_NOT_FOUND`, `TOKEN_REVOKED`, `TOKEN_EXPIRED`). `AUTH_CHECK_FAILED` (503) can be retried.
- **`PushState`:** `submit` sends the invoice, `draft` stores and validates it only, and **absent means submit**. The adapter always sends the value on purpose.
- **Key:** `ReferenceNumber` is the idempotency key (then `UniqueInvoiceNumber`, then `InvoiceID`). Sending it again updates the same record (`action: created`, then `updated`). A resend of an invoice that is already cleared answers `ALREADY_SUBMITTED`.
- **Answer:** synchronous. Each invoice gets a result with `success`, `status` (for example `cleared`), `recordId`, `uuid`, and `peppol.{status, messageId, instanceIdentifier}`. HTTP 201 means all succeeded and 207 means some did not. Errors carry `errorCode`, and a rule failure lists `errors[].{rule, field, message, fix}`.
- **Failures:** `VALIDATION_FAILED` keeps the invoice as a correctable draft, and sending the same reference again updates it. `PEPPOL_REJECTED` means the Access Point refused it. `PEPPOL_QUEUED` means the Access Point was unreachable and KGRN retries on its own.
- **Document types:** 380, 381, 389, 261, 480 and 81. The nine transaction-type flags are `Invoicetransactiontypecode`. KGRN decides the totals, the VAT breakdown, the document shape and the payment branch from the data, so it recomputes totals from the lines.
- **Receiving:** KGRN calls our endpoint with `POST` and the same 217-field JSON (without `PushState`) as the body. The delivery details are headers: `X-KGRN-Event` (`ap.invoice.received`, `ap.credit_note.received`, `erp.webhook.test`), `X-KGRN-Doc-Type`, `X-KGRN-Record-Id`, `X-KGRN-Instance-Id`, `X-KGRN-Received-At`, `X-KGRN-Sender-Id`, `X-KGRN-Receiver-Id`, `X-KGRN-Entity-Id` and `X-KGRN-Entity-Trn`. We answer 2xx. Any other answer is shown as failed in the KGRN portal, where it can be resent. KGRN switches this on per entity ("Use API v2 payload"). Version 1 (an envelope) stays the default.
- **Calls from KGRN are authenticated with a scheme we choose:** none, Bearer, Basic, API key (header or query), OAuth 2.0, JWT, Hawk, OAuth 1.0a or Digest. Use the API key (header) scheme: Bearer does not reach us through Frappe.

## Questions for KGRN
The documents do not answer these. 1 to 3 block the build; the message to send is kept locally in `asp/kgrn/questions-for-kgrn.md` (not committed). Write each answer under its question when KGRN replies, and then finish the matching item below. **Sent: not yet.**

**Blocking**
1. **Reading a status.** What call returns the status of an invoice by `recordId` (the pack mentions a "read API" and does not describe it): method, path and values? Needed most for `PEPPOL_QUEUED`, to learn when it clears or fails. Decides `get_status`. Answer:
2. **Status callbacks.** Is there a webhook when a sent or queued invoice changes status? Only the delivery of received invoices is documented. Decides whether `get_status` can wait for a push. Answer:
3. **Testing a token.** Is there a call that checks a token without creating a record, and that returns the TRN and the registered Peppol ID of the token? Decides `validate_credentials` and the seller TRN and electronic address checks. Answer:

**Sandbox and limits**
4. Is UAT a full Access Point, and which Peppol receivers can it reach (a test receiver ID)? Answer:
5. What are the quotas in UAT and live, what uses one (a `BYPASSED` deemed supply does), what are the rate limits, and what does a 429 look like? Answer:
6. How long can a send take, and is it safe to send again with the same `ReferenceNumber` after a timeout? Answer:

**Received invoices**
7. Is there a call that lists received invoices, as a backstop when our endpoint was down? Decides `fetch_inbound`. Answer:
8. Which header or field identifies a delivered document? There is no document UUID, and we use `X-KGRN-Instance-Id`. Is that right? Answer:

**Behaviour to confirm**
9. **Payment means.** We send `PaymentMeansCode` `1` with no account number. Is that accepted, or is an account number needed? Answer:
10. **Deemed supply.** Answered by KGRN's report documentation: `BYPASSED` is a success. We show it as Cleared. Answer:
11. **Registered Peppol ID.** KGRN uses the ID registered for the token as the seller's electronic address. If ours differs, is the invoice rejected or the value replaced? Answer:

Also ask: whether a newer version of the pack exists, and the dates UAT and live are ready for us.

## Mapping to the interface
- [x] `einvoice/asp_clients/kgrn.py`, `@register_provider`, listed in `registry._load_adapters` and in the provider options. Settings: Endpoint URL (the host, to choose UAT or live), Client Secret (the entity token); Extra Configuration `timeout` (and `inbound_days` if a list call exists). Required settings: `endpoint_url`, `client_secret`
- [x] `kgrn_mapping.py`, `invoice_payload(model)` (a `PayloadBuilder` class), tested against KGRN's `API-Structure.json` (every field we send must exist there): our model to the PINT V2.0 names. Header, seller, buyer, payee, tax representative, delivery, payment means and terms, document allowance and charge, lines with line allowance and charge, billing reference with credit note reason code. The field names come from `Field-Reference.csv`, and `API-Structure.json` is the shape. Numbers are JSON numbers for the 16 numeric fields and strings for the rest. Codes stay strings (`"00000000"`, `"0235"`)
- [x] `submit`: one invoice per call, always with `PushState: "submit"` and `ReferenceNumber` set to our invoice number (stable, so a retry updates the same invoice; the idempotency key is not sent). A document with no due date is due on its issue date (KGRN asks for one). The result maps to a status:
  - `success` with `status: cleared` and `peppol.status: SUCCESS` -> Cleared
  - `success` with another status -> Submitted
  - `VALIDATION_FAILED`, `PEPPOL_REJECTED`, `MAPPING_FAILED` -> `ProviderRejectedError` with the rule IDs and the `fix` text
  - `ALREADY_SUBMITTED` -> not a failure: Submitted, for the status poll to settle (KGRN does not say whether the held document was delivered)
  - `PEPPOL_QUEUED` -> Submitted, with a note. It is not an error, because KGRN retries
  - 401 token errors -> an auth failure the user must fix; 503 `AUTH_CHECK_FAILED`, 5xx, 429 and timeouts -> the retryable errors
- [x] `get_status`: reads the invoice report by number and year. The provider reference is `<number>|<year>` (the `recordId` stays in the stored response). `SUCCESS` and `BYPASSED` -> Cleared, `ERROR` -> Rejected, `DRAFT` -> Submitted; a report that cannot be had yet is a transient error
- [x] `validate_credentials`: calls KGRN's whoami, which creates no invoice
- [ ] `fetch_inbound`: depends on question 7. Without a list call it returns nothing and inbound documents arrive only by push
- [ ] A rejected number is never sent again, as for the other providers (decided in [Phase 9](phase-9-cleartax-adapter.md)). KGRN would allow a corrected resend of a draft, but the log's Retry stays gone for Rejected. A `VALIDATION_FAILED` that is caught by our own validators first never reaches KGRN

## Inbound push receiver
- [x] `asp_clients/kgrn_webhook.py`, modelled on `omega_one_webhook.py`: a guest-allowed method with the company row in the URL, so the receiver finds the credential before it checks it
- [x] Authentication: a token chosen by us, sent by KGRN in an `X-Webhook-Token` header (Frappe refuses an unknown `Authorization: Bearer` before the method runs), stored encrypted as `webhook_secret` on UAE E-Invoice Company Setting (the field Omega One already uses), compared in constant time. Answer 401 on a mismatch and 410 when the row is disabled or is no longer KGRN
- [x] Read the raw body as JSON, log the invoice (not queued: the answer is the receipt, so an accepted delivery cannot be lost) and answer 2xx. `erp.webhook.test` is answered 2xx and nothing else
- [x] A document becomes an `InboundDocument` with `provider_reference` from `X-KGRN-Record-Id` and `model` from the 217 fields (`kgrn_inbound_mapping.py`), mapped to the keys of `inbound.parse_document`. KGRN sends no document UUID, so the Peppol instance ID (`X-KGRN-Instance-Id`) stands in. The whole delivered invoice is kept in the model, so the log holds it. Repeated deliveries are skipped by reference (`inbound.receive_pushed`, under the same lock as a fetch)
- [x] Match the entity by `X-KGRN-Entity-Trn` against the company's TRN, and refuse a delivery for another entity
- [x] Settings: a read-only webhook URL and the token (Webhook Secret) to paste into the KGRN portal; the fields show for KGRN as well as Omega One. There is no registration call, so no "Register Webhook" button. KGRN staff set the endpoint and the auth scheme, and tick "Use API v2 payload"

## Known limits to guard
- [x] **Deemed supply (`01000000`):** the Access Point answers `BYPASSED`: taken and reported to the FTA, with nothing to deliver. KGRN's report treats it as a success, so the adapter maps `BYPASSED` to Cleared on the send and on every poll, with a note that nothing was delivered
- [x] **Margin scheme (`00100000`):** no document-level allowance or charge (a rule-set contradiction). Nothing to build: the model has no document-level allowance or charge, as the builder refuses charges and discounts outside the item rows (`_refuse_untracked_amounts`), and a discount sits on the line
- [ ] **Seller electronic address:** KGRN sends the Peppol ID registered to the token, not ours. Documented in the configuration guide; a check cannot be built without a call that tells us the registered ID
- [ ] **Seller TRN:** `SellerTaxidentifier` must name the taxpayer that owns the token (rule `AE-SELLER-TRN`). Not checked here: it needs a call that tells us whose token it is. KGRN refuses a mismatch with a rule failure that is shown in the log
- [x] **Line period:** a line period must lie inside the invoicing period (`ibr-085`). Not applicable: the model has no line periods
- [ ] **Self-billing (389, 261):** supported by KGRN. Still on hold in this app ([Phase 6](phase-6-einvoicing-pint-ae.md)), so out of scope here

## Tests
- [x] `test_kgrn.py`: 23 tests (the mapper and every outcome of a send; the `API-Structure.json` check is skipped when the documents are not on the machine); recorded responses for created, updated, cleared, `VALIDATION_FAILED`, `PEPPOL_REJECTED`, `PEPPOL_QUEUED`, `ALREADY_SUBMITTED`, each 401 code, 503, a timeout and a batch of 207
- [ ] `to_payload` checked against the nine sample requests in `asp/kgrn/AR Integration/Samples/` (field names and the 16 numeric types), one per transaction type, and a credit note with its billing reference
- [x] `test_kgrn_webhook.py`: valid and wrong token, a disabled row (410), the test event, an invoice and a credit note, a repeated delivery, an entity with another TRN, an empty array in a line
- [x] The scheme-qualified electronic addresses of a delivery (`0235:1010101011`) are read without the scheme. The three slots KGRN leaves empty (`InvoiceObjectId`, `SellerCode`, `BuyerSchemeIdentifier`) are not read: the log needs none of them
- [ ] A sandbox script run by hand through the adapter, once UAT access exists: every document type the builder supports, as was done for ClearTax. It uses new numbers each time

## Documentation
- [x] Architecture doc: a provider section for KGRN
- [x] Configuration doc: the settings, the endpoint hosts, the token, and the inbound URL and token for KGRN staff
- [x] Verification doc: section 10 (the sandbox findings and the answers to the questions above are still to be added)
- [x] User guide: what Submitted means while KGRN retries, and the deemed supply note
- [x] Remaining work list in [README.md](README.md)

## Risks and open points
- The scope is the same as for the other providers, but the status path is not known. If KGRN has no way to read a status, the adapter can only report what the send answered.
- The site must be reachable over public HTTPS for the inbound push.
- Quota use is real money. Tests against UAT must use `draft` unless a send is the point of the test.
- Version 1 of both APIs is frozen and still works. The adapter uses version 2 only.
- KGRN's website lists a different go-live date from other sources (1 Jan 2027 against the MoF dates). The adapter does not depend on it.
