"""A stand-in for the local catalog extension (``gunshop_local_catalog``): the catalog itself is
an in-memory ``CatalogStub``, and the calls the core makes are recorded."""
from __future__ import annotations

from unittest import mock

from ffl_integrations.tests.catalog_stub import CatalogStub

IS_LOCAL = "ffl_integrations.distributor.local_catalog.is_local"
PROVIDER = "ffl_integrations.distributor.local_catalog.provider"


class FakeLocalCatalog:
	def __init__(self):
		self.catalog, self.calls = CatalogStub(), []

	def backend(self):
		return self.catalog

	def status(self):
		return {"local": True, "worker_running": True, "warning": ""}

	def lane_health(self, house):
		return {"lanes": [], "offers_total": 0, "offers_active": 0}

	def sync_now(self, house):
		self.calls.append(("sync_now", house))
		return {"enqueued": [], "deduplicated": [], "worker_running": True}

	def feed_checks(self, house):
		return [{"label": f"Catalog feed ({house})", "ok": True, "detail": ""}]

	def credentials_saved(self, house):
		self.calls.append(("credentials_saved", house))


def use(test, installed: bool = True) -> FakeLocalCatalog | None:
	"""For the rest of *test* the site is Local, with the extension or without it."""
	fake = FakeLocalCatalog() if installed else None
	for target, value in ((IS_LOCAL, True), (PROVIDER, fake)):
		p = mock.patch(target, return_value=value)
		p.start()
		test.addCleanup(p.stop)
	return fake
