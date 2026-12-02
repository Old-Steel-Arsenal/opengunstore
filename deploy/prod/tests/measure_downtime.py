#!/usr/bin/env python3
"""Measure how long a deploy takes the POS down, as a user would see it.

    deploy/prod/tests/measure_downtime.py --url http://127.0.0.1:8080 --site pos.example.com \
        [--user Administrator --password-env ADMIN_PW] [--log probes.jsonl] -- ./deploy/prod/auto_deploy.sh <tag>

Runs the command and, until it exits (plus --tail seconds), probes once per --interval:
  ping   GET /api/method/ping                      (the backend answers)
  page   GET /desk/point-of-sale (logged in) or /login, then HEAD every /assets/… CSS/JS file the
         page links to — a page whose own CSS/JS 404s is down for a clerk even when it is a 200.
A probe is "down" when it is refused, times out, returns a status >= 500, or a linked asset 404s.
Prints, per probe and overall: seconds down (one interval per failed round), the longest
continuous outage, 5xx count, connection errors and asset 404s. Exit status is the command's.
Never point it at production: it is for a local copy of the prod compose stack.
"""

import argparse
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ASSET_RE = re.compile(r"""(?:src|href)=["'](/assets/[^"'?#]+\.(?:js|css))""")


class Prober:
	def __init__(self, url, site, user, password, timeout):
		self.base = url.rstrip("/")
		self.site = site
		self.user, self.password = user, password
		self.timeout = timeout
		self.jar = http.cookiejar.CookieJar()
		self.opener = urllib.request.build_opener(
			urllib.request.HTTPCookieProcessor(self.jar), NoRedirect
		)

	def get(self, path, data=None, method=None):
		"""(status, body) — status is an int, or 'refused' / 'timeout' / 'error:<kind>'."""
		req = urllib.request.Request(self.base + path, data=data, headers={"Host": self.site}, method=method)
		try:
			with self.opener.open(req, timeout=self.timeout) as r:
				return r.status, r.read()
		except urllib.error.HTTPError as e:
			return e.code, e.read() if e.fp else b""
		except (TimeoutError, OSError) as e:
			reason = getattr(e, "reason", e)
			if isinstance(reason, ConnectionRefusedError):
				return "refused", b""
			if isinstance(reason, TimeoutError) or "timed out" in str(reason):
				return "timeout", b""
			return f"error:{type(reason).__name__}", b""

	def login(self):
		if not self.password:
			return False
		body = urllib.parse.urlencode({"usr": self.user, "pwd": self.password}).encode()
		status, _ = self.get("/api/method/login", body)
		return status == 200

	def ping(self):
		status, body = self.get("/api/method/ping")
		ok = status == 200 and b"pong" in body
		return {"probe": "ping", "status": status, "ok": ok}

	def page(self):
		path = "/desk/point-of-sale" if self.password else "/login"
		status, body = self.get(path)
		if status in (301, 302, 303) and self.password:
			# session gone (a new site config, a cache flush): log in again and retry once
			self.login()
			status, body = self.get(path)
		res = {"probe": "page", "status": status, "ok": status == 200, "asset_404": []}
		if status != 200:
			return res
		for asset in sorted(set(ASSET_RE.findall(body.decode("utf-8", "replace")))):
			a_status, _ = self.get(asset, method="HEAD")
			if a_status != 200:
				res["asset_404"].append(f"{asset} -> {a_status}")
		res["ok"] = not res["asset_404"]
		return res


class NoRedirect(urllib.request.HTTPRedirectHandler):
	def redirect_request(self, *_a, **_k):
		return None


def is_5xx(s):
	return isinstance(s, int) and s >= 500


def main():
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("--url", required=True, help="the frontend, e.g. http://127.0.0.1:8080")
	ap.add_argument("--site", required=True, help="Host header (FRAPPE_SITE_NAME_HEADER)")
	ap.add_argument("--user", default="Administrator")
	ap.add_argument("--password-env", default="", help="env var holding the password; unset = probe /login")
	ap.add_argument("--interval", type=float, default=1.0)
	ap.add_argument("--timeout", type=float, default=5.0)
	ap.add_argument("--tail", type=float, default=5.0, help="keep probing this long after the command exits")
	ap.add_argument("--log", help="write every probe as a JSON line here")
	ap.add_argument("cmd", nargs=argparse.REMAINDER)
	args = ap.parse_args()
	cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
	if not cmd:
		ap.error("give the command to run after --")

	password = os.environ.get(args.password_env, "") if args.password_env else ""
	p = Prober(args.url, args.site, args.user, password, args.timeout)
	if password and not p.login():
		sys.exit("login failed before the run: is the stack up and the password right?")
	first = p.ping(), p.page()
	if not all(r["ok"] for r in first):
		sys.exit(f"the site is not healthy before the run: {first}")

	rows, stop = [], threading.Event()
	log = open(args.log, "w") if args.log else None
	t_start = time.monotonic()

	lock = threading.Lock()

	def loop(probe):
		nxt = time.monotonic()
		while not stop.is_set():
			t = time.monotonic() - t_start
			r = probe()
			r["t"] = round(t, 2)
			with lock:
				rows.append(r)
				if log:
					log.write(json.dumps(r, default=str) + "\n")
					log.flush()
			if not r["ok"]:
				print(f"  [{t:6.1f}s] {r['probe']} DOWN {r['status']} {r.get('asset_404') or ''}", flush=True)
			nxt += args.interval
			stop.wait(max(0.0, nxt - time.monotonic()))

	# ping gets its own prober (no login): the page prober's cookie jar stays in one thread
	threads = [threading.Thread(target=loop, args=(f,), daemon=True) for f in (Prober(args.url, args.site, args.user, password, args.timeout).ping, p.page)]
	for th in threads:
		th.start()
	rc = subprocess.call(cmd)
	t_cmd = time.monotonic() - t_start
	time.sleep(args.tail)
	stop.set()
	for th in threads:
		th.join()

	print(f"\n== downtime report ({t_cmd:.0f} s command, exit {rc}, interval {args.interval:g} s)")
	summary = {"command_seconds": round(t_cmd, 1), "exit": rc}
	# Each probe runs in its own thread at --interval; a failed probe counts as down until that
	# probe's next result (real time, not rounds: a slow page probe is not undercounted).
	end_t = time.monotonic() - t_start

	def outages(series):
		"""[(t, ok)] sorted -> (seconds down, longest continuous outage)."""
		down = longest = cur = 0.0
		for i, (t, ok) in enumerate(series):
			span = (series[i + 1][0] if i + 1 < len(series) else end_t) - t
			if ok:
				cur = 0.0
			else:
				down += span
				cur += span
				longest = max(longest, cur)
		return down, longest

	for name in ("ping", "page", "either"):
		rs = rows if name == "either" else [r for r in rows if r["probe"] == name]
		if name == "either":
			# the site is down at t when the latest result of either probe at t is a failure
			last, series = {}, []
			for r in sorted(rows, key=lambda r: r["t"]):
				last[r["probe"]] = r["ok"]
				series.append((r["t"], all(last.values())))
		else:
			series = [(r["t"], r["ok"]) for r in rs]
		down, longest = outages(series)
		s = {
			"probes": len(series),
			"seconds_down": round(down, 1),
			"longest_outage_s": round(longest, 1),
		}
		if name != "either":
			s["5xx"] = sum(1 for r in rs if is_5xx(r["status"]))
			s["conn_errors"] = sum(1 for r in rs if isinstance(r["status"], str))
			s["timeouts"] = sum(1 for r in rs if r["status"] == "timeout")
		if name == "page":
			s["asset_404_rounds"] = sum(1 for r in rs if r.get("asset_404"))
		summary[name] = s
		print(f"  {name:6} {json.dumps(s)}")
	print("SUMMARY " + json.dumps(summary))
	sys.exit(rc)


if __name__ == "__main__":
	main()
