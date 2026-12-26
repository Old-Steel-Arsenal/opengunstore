# FastBound API — Integration Notes

> Source: `https://cloud.fastbound.com/swagger/index.html`
> Spec snapshots fetched into this directory (git-ignored, not committed):
> - `v1-account.json` — main API (96 endpoints)
> - `v1-partner.json` — account creation + transfer between FastBound accounts (2 endpoints)
> - `v1-webhookmodels.json` — webhook event payload schemas

Fetch (or refresh) them with `scripts/fetch_fastbound_spec.sh`; the specs are git-ignored. The script fails on HTTP errors, verifies TLS, and only replaces a spec once the download parses as JSON. When a spec changed, the previous copy is kept next to it as `<name>.prev.json`, so `diff docs/fastbound/v1-account.prev.json docs/fastbound/v1-account.json` shows upstream API changes (useful in ERPNext upgrade reviews). Re-running when nothing changed leaves the `.prev.json` alone.

---

## 1. Authentication & request envelope

The spec does not expose security schemes. FastBound's documented scheme, which the client uses, is HTTP Basic with the account's API key as the username and an empty password (details in section 6; the key and webhook secret live in the FastBound Settings doctype, encrypted).

Every Account-API call carries:

| Where | Name | Required | Purpose |
|---|---|---|---|
| Path | `accountNum` | yes | FastBound account number |
| Header | `X-AuditUser` | yes, on POST / PUT / DELETE | Who-changed-what audit (the POS sends the Audit user from FastBound Settings on every call) |
| Header | `x-api-version` | optional | API version pin (the client always sends `1.0`) |
| Auth | `Authorization: Basic ...` | yes | API key as username, empty password |

Base URL: `https://cloud.fastbound.com/{accountNum}/api/...`

## 2. Namespaces (13 tags)

| Tag | Endpoints | Our use |
|---|---|---|
| **DispositionsV1** | 27 | FFL transfer / return / destruction. Never a sale to an individual (4473) and never theft or loss |
| **AcquisitionsV1** | 18 | Trade-in / new stock receipt / dealer transfer in |
| **ContactsV1** | 13 | Find an existing customer or FFL contact; a new one is created inside the acquisition or disposition |
| **ItemsV1** | 11 | Firearm lookup (one FastBound item = one Serial No), corrections, undispose |
| SmartListsV1 | 14 | The `AcquireType` and `DisposeType` values (section 6, Cached lists) |
| WebhooksV1 | 5 | Not called: the webhook is registered by hand in FastBound (section 6) |
| Form4473sV1 | 1 | Download printed 4473 PDF (only) |
| MultipleSaleReportsV1 | 1 | Not called (3310.4 multi-handgun report) |
| InventoryV1 | 2 | Not called (bulk location check) |
| AccountV1 | 1 | Test Connection |
| AttachmentsV1 / DownloadsV1 / UsersV1 | 1 each | Not called |

**Note**: Form4473s exposes only `Download`. Filling out a 4473 happens **inside FastBound's hosted UI**, not via API. The POS holds the order in Draft and sends the cashier to FastBound's Form4473s page; FastBound fires `form4473.completed` when the form is done, and the webhook handler matches the disposition's items back to the invoice by serial (`fastbound/pos_4473.py`).

## 3. Webhooks (54 event schemas)

Event categories observed:

- **Acquisition**: Created, Committed, Deleted, Transfer
- **Disposition**: Committed, Edited, Deleted, ItemsAdded, ItemsEdited, ItemsRemoved
- **Form4473**: Completed
- **Contact**: Created, Edited, Deleted
- **Item**: Imported, Edited, Deleted, Undeleted, Undisposed
- **Inventory**: LocationMoved, LocationVerified, NotFound
- **MultipleSaleReport**: Transmitted

FastBound's API can create a subscription (`POST /{accountNum}/api/Webhooks`; event types via `GET /Webhooks/Events`). The POS does not call it: register the webhook by hand, as section 6 says.

The POS handles two events and logs any other one it receives:

- `form4473.completed` writes the 4473 and the NICS result on the draft POS Invoice that holds the gun's serial. On a NICS Proceed it also books the disposition of each gun, and the invoice can then be submitted. When the form ends Denied or voided, it cancels the dispositions an earlier Proceed had booked, as long as the invoice is still a draft.
- `disposition.committed` sets NICS to Proceed on that invoice and books the dispositions the form did not, which is how a delayed check clears. It also takes a gun that was disposed directly in FastBound, without a 4473, out of stock.

## 4. CreateDisposition Command — top-level fields

The POS does not send this command. It posts `Dispositions/CreateAndCommit`, which takes most of the same fields plus the contact and the items in one call. The POS fills only the fields marked "Sent".

| Field | Type | Notes |
|---|---|---|
| `externalId` | string | Sent: the FFL Disposition's name |
| `date` | date-time | Sent: the disposition date |
| `type` | string | **required** here. Sent for a transfer or return: the FFL Disposition's type (Dealer Transfer, FFL Transfer, Return). A destruction sends `requestType: Destroyed` instead |
| `note` | string | Sent: the disposition's notes, when it has any |
| `ttsn` | string | Transaction Tracking Serial Number |
| `generateTTSN` | boolean | Server-generated TTSN |
| `otsn` | string | Original TTSN (corrections) |
| `purchaseOrderNumber` | string | |
| `invoiceNumber` | string | |
| `shipmentTrackingNumber` | string | UPS / FedEx |
| `isManufacturingDisposition` | boolean | NA for retail/dealer |

Items, contact, 4473 link arrive via secondary endpoints (`AttachContact`, `Items`, etc.) — see the fetched `v1-account.json` for the full path tree.

## 5. How the integration is wired

1. **Settings doctype** `FastBound Settings` (in `ffl_integrations`): account number, API key (encrypted), base URL, audit user, webhook secret, look-up-FFL switch, request timeout (section 6 explains the fields).
2. **Client** `ffl_integrations.fastbound.client.FastBoundClient`: a thin REST wrapper that reads the settings, paginates on the consumer's side and retries 429/5xx with exponential back-off (GET, PUT and DELETE; a POST is not repeated).
3. **Webhook receiver** `ffl_integrations.fastbound.webhook.fastbound_event`: verifies FastBound's `X-FastBound-Signature` header (`t=<ts>,v1=<hex>`, HMAC-SHA256 over `<ts>.<raw body>`) with the webhook secret. It answers 401 when the signature is missing, malformed or wrong (and, with the same response, when no webhook secret is saved or the integration is switched off on the site) and for an event created more than 75 hours ago; it answers 200 otherwise, so FastBound does not retry or disable the webhook over a handler error; handler errors are logged, not returned. The limit is that long because FastBound resends a failed delivery for 72 hours with the time of the event, not of the resend. Each delivery is handled once: an Integration Request row named after the signature records it, and a repeat is acknowledged with `duplicate` and changes nothing. A delivery whose handler failed leaves no row.
4. **Outbound pushes**, wired in `hooks.py`:
   - `FFL Acquisition` submit enqueues an Acquisition push, cancel enqueues the delete; `FFL Disposition` submit and cancel push or cancel non-4473 dispositions (transfers, returns, destruction). FastBound does not take a committed acquisition out of the book on that delete: the record keeps a `DELETE failed` sync error until a person deletes the item in FastBound (an amendment or a new receipt of the same gun takes the entry over instead). Receive Goods pushes its acquisitions synchronously inside the receive transaction. If FastBound rejects one, the whole receive is rolled back. Guns of that receipt that FastBound had already accepted stay in its book, and receiving again links them.
   - Retail 4473 dispositions are never created through the API (POST `/Form4473s` is 405): the cashier completes the 4473 in FastBound and the webhook ties it back.
5. **Reconciliation**: daily jobs retry failed pushes and deletes and email a list of the records still unsynced (an error marked `[TERMINAL]` is not retried and needs a person); a per-gun diff (`fastbound/reconcile.py`) compares a Serial No's identity fields with the FastBound item and applies the operator's per-field choice; the bound-book sync previews, then removes on confirmation, guns that FastBound shows as disposed but that are still in stock here (guns held at a consignment dealer are left alone).

## 6. Settings page: what the one-line descriptions leave out

The form keeps one sentence per field. The reasoning behind the fields that
have any lives here.

- **Enable FastBound** — unchecked, nothing is pushed to the electronic bound
  book, no webhook is accepted and the sync/reconcile jobs stop, but FFL
  Acquisition / FFL Disposition records are still created locally, so the POS
  keeps its own A&D book. Firearm sales then need **FFL Settings → Paper 4473
  Mode**, which replaces the FastBound 4473 flow with a counter attestation.
  Takes effect on the next POS page load — reload any till that is already
  open, or it keeps acting on the old setting.
- **Base URL** — required and deliberately not defaulted. A default would point
  a brand-new site at the live bound book (`https://cloud.fastbound.com`) out of
  the box, so a dev or test site would write real acquisitions and dispositions
  to the real ledger before anyone had stated an intent. Set the production URL
  only on the production site; use the FastBound test account's URL everywhere
  else. Blank stops the integration rather than redirecting it.
- **API key** — sent as the HTTP Basic username with an empty password, which
  is FastBound's documented scheme. Stored encrypted. The API version header
  (`x-api-version: 1.0`) is a constant in the client, not a setting: the
  request shapes are tied to it.
- **Audit user** — the `X-AuditUser` header FastBound records on every change.
- **Webhook** — register
  `https://<your-site>/api/method/ffl_integrations.fastbound.webhook.fastbound_event`
  in FastBound → Settings → Webhooks, subscribed to `form4473.completed` and
  `disposition.committed`; the shared HMAC secret from that screen verifies the
  inbound POSTs.
- **Look up FFL on push** — FFL Dealer acquisitions, and transfers to a dealer
  FastBound has no contact for (except Type 03), send `lookupFFL=true` so
  FastBound populates the contact from its own FFL database. Switch it off only
  on a test account whose FFL numbers that lookup does not know; FastBound then
  accepts the FFL string as-is.
- **Cached lists** — the AcquireType and DisposeType values (presets + custom).
  The first fill the Acquisition Type dropdown; the Disposition Type dropdown is
  the POS's own list. **FastBound › Sync FastBound Lists** refreshes them; a daily
  job also does.
