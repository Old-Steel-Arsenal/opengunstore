# Data Service

The Data Service is an optional HTTP service the POS reads for shared data: the cross-distributor product catalog, offers, the national FFL directory and the extension update feed. The POS works without it.

- **Connection:** Data Service Settings (endpoint, client id, secret). Test Connection records the contract version the service reports. Credentials come from whoever runs the service.
- **Contract:** [catalog-api/README.md](https://github.com/Old-Steel-Arsenal/opengunstore/blob/develop/docs/catalog-api/README.md) (semantics, authentication, conformance runner) and [catalog-api/openapi.json](https://github.com/Old-Steel-Arsenal/opengunstore/blob/develop/docs/catalog-api/openapi.json) (shapes). Any service that passes the conformance runner can be used; the hosted service and the local catalog implement the same contract.
- **Client:** `ffl_integrations/data_service/client.py`. Every caller goes through `require()` or the catalog selector. `ffl_integrations/tests/test_data_service_off.py` enforces it and holds the list of exceptions (the settings page's own connection checks, EZ Check, the update feed).

## Without it

The counter, receiving, inventory, serials, storage, the cash drawer and reports; the bound book and 4473 through FastBound; local ATF FFL records and live FFL checks through the ATF Form Scraper provider; WooCommerce, GunBroker, Payroc, ShipStation; distributor accounts as ordering providers; extensions by upload or Git.

## Capabilities

One function decides what the POS can do: `ffl_integrations.data_service.capabilities()`. The desk reads it as `frappe.boot.ffl_capabilities`; pages that refresh call `ffl_integrations.data_service.get_capabilities`. The answer is cached until the next commit or rollback, and dropped when Data Service Settings or a Distributor is saved, or an extension is switched. A capability whose settings cannot be read is `unknown`: not off, so no notice, no refusal, no clean-up, and the category mirror job skips that tick. An unknown capability name raises `ValueError`.

| Capability | Values | On when | Off |
|---|---|---|---|
| `catalog` | `data_service`, `local`, `off` | Catalog source is **Local**; or the connection is filled in; or an enabled distributor reads its own complete catalog service. Judged per read: a read for one house goes to the first Distributor row (by priority, disabled rows included) that names an endpoint, else Data Service Settings; a read across houses needs Data Service Settings | Catalog searches show "Distributor catalog is not set up." with a **Set it up** link (without System Manager: "Ask a manager to set it up"); endpoints that need a catalog row answer 417; the Distributors page shows the same notice once, above the cards |
| `category_tree` | `data_service`, `off` | Connected and the source is not Local | The category mirror does not run; **Categories › Run category mirror** answers 417 |
| `ffl_national_search` | `data_service`, `off` | Connected (whatever FFL Settings › live check provider is) | FFL searches use this store's ATF FFL Records only ("National FFL search is not set up"); EZ Check follows FFL Settings regardless |
| `extension_updates` | `data_service`, `off` | Connected | No update cards; the Extensions footer says "Update service not configured" |
| `ai` | `connected`, `off` | An installed extension answers `gunshop_ai_connected` ([Hooks](extensions/hooks.md#gunshop_ai_connected)) | — |

Rules every surface follows:

- **Screens** use the shared notice (`ffl.capabilities.notice`, `ffl_core/public/js/capability_notice.js`) and check the capability before sending a request the server would refuse. A 417 `CapabilityOff` shows the same notice, also for a call made with `silent: true`.
- **Endpoints** raise `CapabilityOff` (a `ValidationError`, HTTP 417), never a 500.
- **Scheduled jobs** return without writing when off, and clear their own stale state once on a confirmed off. The feed watchdog (every 15 minutes) is the exception: an enabled drop-ship house whose catalog is off counts as stale. The alert recipients get an email, and the drop-ship extension publishes 0 stock for the house if its zero-stock setting is on.
- **Error Log:** nothing for an off capability; a failure of something that is set up is logged.

## Local catalog

An experimental alternative to the hosted catalog for a new self-hosted store: the POS downloads each distributor's feeds with the store's own credentials (RSR over FTPS, Sports South's inventory web service, Lipsey's dealer API) into local tables and serves the same catalog reads. FFL search and the update feed still need the Data Service.

1. `COMPOSE_PROFILES=catalog` in `deploy/prod/.env`, then `./deploy/prod/up.sh up -d --no-deps queue-catalog` (starts the `queue-catalog` worker). Do not run a bare `up -d` on a running stack: it starts the `configurator` again, which drops the installed extensions from `sites/apps.txt` ([Upgrades](self-hosting.md#upgrades)).
2. **Data Service Settings › Catalog source** = **Local** (new installs only).
3. The feed logins: **RSR Settings › Account › Catalog feed**, **Sports South Settings › Account**, **Lipseys Settings › Account**, and an enabled Distributor row per house (`rsr`, `ss`, `lipseys`). The RSR section shows only once step 2 is saved.
4. **Distributors › Test Connection** on a house's card shows a catalog-feed row; **Sync now** (System Manager) queues every lane of a house without skipping any guard.

Budget 2 GB of RAM and 2 GB of disk on top of the stack. Classification copies the Data Service's rules, with deliberate deviations that are all stricter:

- FFL-flagged receivers in RSR's upper and conversion-kit departments are firearms, also a lower sold with parts, a buffer or an upper.
- An RSR row with a blank or unknown department is FFL-required.
- There is no antique list, so every Lipsey's Muzzleloader and Revolver is FFL-required, and a black-powder gun that Sports South flags stays FFL-required. RSR's Black Powder Firearms department is not FFL-required.

Moving from Local to a Data Service is supported. Fill in the connection first: the save checks that the service answers, and every registered change-feed cursor is cleared. The other way is refused once the site holds a cursor. Lanes, schedules and guards are in `ffl_integrations/catalog_local/` (`sync.py`, `drivers/`).
