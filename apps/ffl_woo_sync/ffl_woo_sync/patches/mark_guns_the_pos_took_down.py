"""Mark the guns the POS itself took off the website before it recorded that, so each returns to
sale when the gun comes back.

``woo_channel_delisted`` tells a machine's take-down from a person's. Older versions set it for a
GunBroker sale only. A hidden page whose gun is away now (sold, consigned, on an order) is taken as
the POS's; one whose gun is on the shelf was hidden by a person and stays as it is.
"""
from __future__ import annotations

import frappe

from ffl_core.crm.interface import DEAL_HOLD_KIND
from ffl_core.reservations import CHANNEL_WOO, counter_holds_of, serial_shelf_state, shelf_state_columns

MARK = "woo_channel_delisted"


def _pos_takes_it_down(state: dict) -> bool:
	"""Whether a gun in this ``serial_shelf_state`` is one whose page the POS takes down."""
	detail = state["detail"]
	if state["reason"] == "counter_hold":  # a parked ticket and a deal hold keep the page up
		return detail.get("kind") not in ("pos", DEAL_HOLD_KIND)
	if state["reason"] == "channel_reserved":  # a GunBroker hold has always left its mark
		return detail.get("channel") == CHANNEL_WOO
	return state["reason"] in ("not_active", "no_warehouse", "consigned_out")


def execute():
	if not frappe.db.has_column("Serial No", MARK):
		return
	guns = frappe.get_all("Serial No", fields=["name", *shelf_state_columns()], filters={
		"woo_product_id": ["is", "set"], "woo_delisted": 1, MARK: 0})
	holds = counter_holds_of([g.item_code for g in guns if g.status == "Active"])
	for gun in guns:
		if _pos_takes_it_down(serial_shelf_state(gun.name, row=gun, holds=holds.get(gun.item_code, {}))):
			frappe.db.set_value("Serial No", gun.name, MARK, 1, update_modified=False)
