# Release downtime: where it went, and the plan for the rest

A store runs one host with one compose stack (MariaDB, two redis, one gunicorn backend, websocket,
queue workers, scheduler, the frontend nginx, a host Caddy in front). `deploy/prod/auto_deploy.sh <tag>`
rolls a release out on it. This page records what that cost in downtime, what the script does now, what
is still not zero, and the design for the rest (blue/green for code-only releases, a measured maintenance
window for releases that change the schema). The blue/green part is a proposal, not implemented.

## Measuring it

`deploy/prod/tests/measure_downtime.py` runs a command (the deploy) and probes the site once a second
while it runs, as a clerk would see it:

* `ping`: `GET /api/method/ping`
* `page`: `GET /desk/point-of-sale` as a logged-in user, then `HEAD` on every `/assets/…` CSS/JS file
  that page links, because a desk whose own CSS or JS returns 404 is down even when the page itself is a 200.

A probe is down when the connection is refused or reset, times out, gets a status of 500 or higher, or
a linked asset does not load. The report gives seconds down (real time, from one failed probe to the
next good one), the longest single outage, 5xx and connection-error counts, and rounds with a missing
asset.

```bash
ADMIN_PW=… deploy/prod/tests/measure_downtime.py --url http://127.0.0.1:8080 --site pos.example.com \
  --password-env ADMIN_PW --log probes.jsonl -- ./deploy/prod/auto_deploy.sh <tag>
```

Never point it at production. The numbers below come from a local copy of the production compose
stack (the same `up.sh`, compose files and images). It ran a fresh site with one extension installed (the
`ext_hello` fixture, which ships a desk bundle) on an Apple Silicon Mac, so the amd64 images ran under
emulation and every step is slower than on a store's host. Before each run the stack was reset to the
same volume snapshot (the release before) and warmed with one page load. Two kinds of release:

* **code-only**: a new image with the same `ffl_core` version, so the extension replay takes its cached pass.
* **release**: a new image with a new `ffl_core` version, so every extension is compiled again (the
  replay stamp includes the core version).

| Script | Release | Seconds down | Longest outage | 5xx | Refused / reset | Asset rounds |
|---|---|---|---|---|---|---|
| before | code-only, and `pull` brought a new MariaDB build | 112.6 | 67 | 15 | 98 | 0 |
| before | code-only | 107.0 | 56 | 33 | 74 | 0 |
| before | release | 80.0 | 46 | 23 | 57 | 0 |
| after | code-only | 2.0 | 2 | 0 | 2 | 0 |
| after | release | 1.0 | 1 | 0 | 1 | 0 |
| after | release (repeat) | 7.0 | 7 | 0 | 7 | 0 |
| after, through Caddy with `lb_try_duration` | code-only | 6.3 | 6.3 | 0 | 0 | 1 |

What is left in the runs without Caddy is the frontend container being replaced: nothing listens on the
published port for about a second (six in one run, on this emulated host). Through Caddy no request
failed: Caddy held the requests that arrived during the swap and retried them. One request was held
longer than the probe's 5 s timeout, which the probe counts as down, and one page round linked a desk CSS
file the new frontend did not have yet (the old asset map, between the frontend swap and the gunicorn
reload). Every deploy now logs how long its migrate took. Here it was 26 s, with the new code already
serving the old schema, as before.

## Where the time went (before)

1. **`up.sh pull` pulled every image**, including the floating `mariadb:11.8`, `redis:8.6-alpine` and
   ofelia tags. When upstream had published a new build, `up -d` recreated the **database** and
   redis in the middle of a POS release, which was an unreviewed database upgrade and a longer outage.
   It happened in the first measured run.
2. **`up -d` recreated every app container at once.** The site stayed down until the backend had replayed
   the extension layer and gunicorn had booted. The replay holds a lock shared by all six containers, and
   each took its cached `bench build --using-cached` pass (about 6 s here, about 3 s on a store) one after
   the other. The frontend usually came last, so nginx was the last to listen.
3. **A FLUSHALL of redis-cache, a restart of every app container, a second replay wait, and a frontend
   restart**, only to stop the app serving the old release's asset hashes. This was the second outage.
4. `bench migrate` ran while the new code already served the old schema, as it still does (see below).

## What the script does now (code-only path)

1. **Only the POS image is pulled** (`up.sh pull backend`). The database, redis and cron images are left
   to a window of their own.
2. **The extension layer is prepared by the new image before anything is replaced.** The configurator
   runs, then a one-off container of the new image runs the entrypoint (`up.sh run --rm --no-deps backend
   true`). Its replay compiles what the new core needs and writes the stamps, while the old release keeps
   serving. A rebuild no longer empties `dist` first, and it keeps the previous build's files for one
   generation (`apps-ext/.built/<id>.files`), so pages the old release renders keep finding their
   extension bundles until the swap.
3. **The workers are recreated first** (websocket, queues, scheduler), which costs no page downtime.
4. **The backend is swapped, not stopped.** A second backend container of the new image starts next to
   the old one (`--scale backend=2 --no-recreate`). Once it has finished its replay and answers
   `/api/method/ping` for the site, the old one gets SIGTERM (gunicorn closes its socket and finishes the
   requests in flight) and is removed. The frontend nginx resolves `backend` through Docker's DNS per
   request (`deploy/prod/nginx/frappe.conf.template`, mounted by `compose.frontend.yaml`) and retries a
   refused connection on the other address, so no request fails during the swap. If the new backend never
   answers, it is removed, the old one keeps serving, and the deploy fails.
5. **The frontend is recreated.** Its replay now only links files (`EXT_REPLAY_STATIC=1`: when every
   stamp is current, it links `sites/assets/<id>` and takes neither the lock nor `bench build`), so it
   listens again within about a second.
6. **The assets map is refreshed without a restart:** `DEL assets_json` in redis-cache, then an in-place
   gunicorn reload (`ext-reload.sh`: HUP, new workers forked, old ones finish their requests). A redis
   DEL alone is not enough. Each gunicorn worker keeps the map in `frappe.client_cache`, and on this stack
   neither a DEL nor a SET of the key changed what a running worker rendered during the copy's 10-minute
   life. That is why the old script restarted everything.
7. Install new apps, `set-config host_name`, then migrate (now logged with its duration), the extension
   switch check and `clear-cache`, as before.

The Python containers also take their cached replay pass after releasing the shared lock, so containers
that start together no longer queue for about 3 s each.

## What is still not zero

* **About 1 s while the frontend container is replaced.** Its port is published on the host, so the old
  container must be gone before the new one can bind it. `deploy/prod/Caddyfile.example` now sets
  `lb_try_duration 10s`, so Caddy retries a refused connection instead of returning a 502. Each store's
  Caddyfile is host configuration and has to be changed by hand. Blue/green (below) removes the swap.
* **The migrate still runs while the new code serves the old schema**, as before, for as long as the
  migrate takes (about 20 s for a no-op migrate here; 54 s for the CI upgrade regression, main to develop
  on a seeded site). That is fine for a code-only release and the reason the schema path below exists.
* **For a few seconds during the swap, both releases serve requests**, on the old schema.
* **The websocket and the queue workers are recreated.** Realtime updates reconnect. A background job
  running when its worker is stopped gets the container's stop timeout (as before).
* **Database / redis / cron image updates** are no longer picked up by a POS deploy. They need a window
  of their own: `up.sh pull db redis-cache redis-queue cron && up.sh up -d`, a restart of those services.
* **The first deploy with this change** starts from a frontend that still has the old nginx template, so
  that one run still has a short outage when the old backend stops. Every deploy after it has the
  numbers above.

## Blue/green for code-only releases (proposal)

The step after this one: never replace a container that is serving.

**Shape.** Split the stack into a shared project (db, redis-cache, redis-queue, cron, and the `sites` and
`apps-ext` volumes) and two app projects, `blue` and `green`. Each app project has a frontend, backend
and websocket on the shared network and volumes, published on its own loopback port (8080 / 8081). Only
one color runs the queue workers and the scheduler (the scheduler must be a single instance). They move
to the new color after the switch, which costs no downtime. The host Caddy proxies to the active color's
port. The active port is one line in a file Caddy imports (`/etc/caddy/pos-upstream.caddy`), and a
`caddy reload` switches it gracefully (open connections finish on the old color).

**Rollout of a code-only release (same schema):**

1. Pull the image. Run the warm-up replay with the new image (as now).
2. Start the idle color with the new image. Health-check it on its own port: the replay marker, then
   `/api/method/ping`, then one desk page as a test user whose assets all load.
3. Point Caddy at it and `caddy reload`. Then `DEL assets_json`, then reload the new color's gunicorn
   in place (`ext-reload.sh`), as now.
4. Move the workers and the scheduler to the new color. Stop the old color after a drain of about 30 s,
   but keep its containers: **rollback is pointing Caddy back** (seconds) as long as no migrate has run.

Expected downtime: none from the switch itself, since Caddy finishes open requests on the old color and
sends new ones to the new color. What remains is the `assets_json` gap between the switch and the
reload, about 1 s. The cause is that the key is shared and per-image, which needs a change in Frappe
(a key per build) or a `before_request` hook that scopes the key; this repository does not patch the
framework.

**Cost on a store's host** (2 cores, 7.6 GB, peak about 29% memory): the second color's backend is about
0.6 GB (measured here under emulation, so likely less natively), its frontend and websocket about 60 MB
each, so the peak rises to about 37% for the minutes of overlap. The CPU is the tighter limit: the new
color's replay and gunicorn preload compete with the serving one on 2 cores, so counter latency rises for
about a minute. Run releases outside opening hours, as now.

**What it needs:** an `up.sh` that takes the color and the shared project, the Caddy import file on each
host (one-time, by hand, through the private deploy repository), and a `deploy` script that picks the
idle color. The data volumes and the image stay as they are.

**How to tell a code-only release from a schema change:** at build time, CI writes an image label with a
hash of every app's `patches.txt`, `*/doctype/*/*.json`, fixtures and custom fields (the inputs of
`bench migrate`). The same hash on both colors means code-only. A different hash, or a label missing on
either side, takes the schema path.

## Releases that change the schema (framework upgrades, new patches)

Old code on a migrated schema is not guaranteed safe (patches rewrite data), and new code on the old
schema is what runs today during the migrate. For these releases, close the site for exactly the
migrate:

1. Pull, warm-up replay, start the new color (or the new backend in the current script) and health-check
   it, all while the old release serves.
2. `bench --site <site> set-maintenance-mode on`. Every request then gets Frappe's 503 (`SessionStopped`).
   With `allow_reads_during_maintenance: 1` in site_config, Frappe runs requests in read-only
   transactions instead, so lookups keep working and sales and saves fail. Then
   `bench --site <site> ready-for-migration` until no background job is pending (it checks three times,
   1 s apart), and pause the workers.
3. Back up the database (`bench --site <site> backup`), because the rollback of a schema change is a
   restore, then migrate with the new code.
4. Switch the traffic to the new release, turn maintenance mode off, start the workers on the new
   release.

**How long the window is.** The window is the migrate plus about 5 s of switching, plus the backup if it
is taken inside the window:

| Measured | Migrate |
|---|---|
| no pending patches, this local stack (emulated) | 20 s |
| CI upgrade regression, main to develop, seeded site (self-hosted runner) | 54 s |
| ERPNext / Frappe minor upgrade | not measured yet |

`auto_deploy.sh` now logs `==> migrate took N s` on every deploy, so each store's real figure is in its
deploy log. Measure the framework number on the next upgrade rehearsal (`make ci-upgrade-test`, or this
stack with the probe) before promising a window to the stores.
