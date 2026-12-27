"""Unit tests for the planning half of scripts/ci/parallel_tests.py.

python3 -m unittest discover -s scripts/ci -p 'test_*.py'
"""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import parallel_tests as pt  # noqa: E402
import parallel_worker as pw  # noqa: E402
import upgrade_seed as seed  # noqa: E402


class Discover(unittest.TestCase):
	def test_walks_like_frappe_discovery(self):
		with tempfile.TemporaryDirectory() as apps:
			pkg = Path(apps) / "demo_app" / "demo_app"
			files = {
				"tests/test_alpha.py": "def test_a(): pass\ndef test_b(): pass\n",
				"doctype/thing/test_thing.py": "class T:\n    def test_x(self): pass\n",
				"tests/helpers.py": "def test_not_a_module(): pass\n",
				"tests/test_runner.py": "def test_skipped(): pass\n",
				"public/test_asset.py": "def test_skipped(): pass\n",
				"doctype/doctype/boilerplate/test_template.py": "def test_skipped(): pass\n",
			}
			for rel, body in files.items():
				(pkg / rel).parent.mkdir(parents=True, exist_ok=True)
				(pkg / rel).write_text(body)
			self.assertEqual(pt.discover(apps, ["demo_app"]), {
				"demo_app.doctype.thing.test_thing": 1,
				"demo_app.tests.test_alpha": 2,
			})


class Select(unittest.TestCase):
	FOUND = {"a.tests.test_x": 3, "a.tests.test_y": 1, "b.tests.test_z": 2}

	def test_empty_keeps_everything(self):
		self.assertEqual(pt.select(self.FOUND, ""), self.FOUND)

	def test_named_modules_only_in_either_separator(self):
		self.assertEqual(pt.select(self.FOUND, "a.tests.test_y, b.tests.test_z"), {"a.tests.test_y": 1, "b.tests.test_z": 2})

	def test_a_name_that_does_not_exist_stops_the_run(self):
		with self.assertRaises(SystemExit) as caught:
			pt.select(self.FOUND, "a.tests.test_x a.tests.test_gone")
		self.assertIn("a.tests.test_gone", str(caught.exception))


class Planning(unittest.TestCase):
	def test_measured_seconds_win_and_new_modules_get_the_average_per_test(self):
		modules = {"a": 10, "b": 5, "new": 4}
		w = pt.weights(modules, {"a": 20.0, "b": 10.0, "gone": 99.0})
		self.assertEqual(w, {"a": 20.0, "b": 10.0, "new": 8.0})

	def test_without_history_every_test_weighs_the_same(self):
		self.assertEqual(pt.weights({"a": 3, "empty": 0}, {}), {"a": 0.6000000000000001, "empty": 0.2})

	def test_partition_balances_heaviest_first_and_keeps_each_group_sorted(self):
		groups, loads = pt.partition({"m1": 30, "m2": 20, "m3": 20, "m4": 10, "m5": 10}, 2)
		self.assertEqual(sorted(loads), [40, 50])  # the best split of these weights
		self.assertEqual(sorted(m for g in groups for m in g), ["m1", "m2", "m3", "m4", "m5"])
		self.assertTrue(all(g == sorted(g) for g in groups))

	def test_a_short_run_does_not_clone_sites_it_cannot_fill(self):
		self.assertEqual(pt.workers_worth({"a": 5, "b": 3}, 6), 1)
		self.assertEqual(pt.workers_worth({"a": 30, "b": 35}, 6), 3)
		self.assertEqual(pt.workers_worth({"a": 3000}, 6), 6)
		self.assertEqual(pt.workers_worth({}, 6), 1)

	def test_more_workers_than_modules_drops_empty_groups(self):
		groups, _ = pt.partition({"only": 5}, 4)
		self.assertEqual(groups, [["only"]])


class History(unittest.TestCase):
	def test_own_measurements_win_and_the_committed_ones_fill_the_gaps(self):
		"""A CI cache can be evicted, or hold one shard's modules only: the split must not fall back to test counts."""
		with tempfile.TemporaryDirectory() as tmp:
			base, own = Path(tmp, "base.json"), Path(tmp, "own.json")
			base.write_text('{"a": 100, "b": 5}')
			own.write_text('{"a": 40}')
			with mock.patch.object(pt, "BASE_TIMINGS", base):
				self.assertEqual(pt.history(str(own)), {"a": 40, "b": 5})
				self.assertEqual(pt.history(str(Path(tmp, "evicted.json"))), {"a": 100, "b": 5})
				self.assertEqual(pt.history(""), {"a": 100, "b": 5})

	def test_the_committed_history_covers_nearly_every_module(self):
		"""Refresh scripts/ci/test_timings.json from the "module seconds" of a full run when this fails."""
		apps = Path(__file__).resolve().parents[2] / "apps"
		modules = pt.discover(apps, ["ffl_core", "ffl_integrations", "ffl_woo_sync"])
		known = pt.read_json(pt.BASE_TIMINGS, {})
		self.assertGreater(len([m for m in modules if m in known]) / len(modules), 0.8)


class UpgradeSeed(unittest.TestCase):
	"""upgrade_seed.py: which modules fill the old site, and when that counts as nothing."""

	def test_comments_and_modules_the_old_release_lacks_are_left_out(self):
		listed = seed.listed("# why\na.tests.test_x   # returns\n\na.tests.test_new\n")
		self.assertEqual(listed, ["a.tests.test_x", "a.tests.test_new"])
		with tempfile.TemporaryDirectory() as apps:
			old = Path(apps, "a", "a", "tests", "test_x.py")
			old.parent.mkdir(parents=True)
			old.write_text("")
			self.assertEqual(seed.in_release(listed, apps), ["a.tests.test_x"])

	def test_a_document_type_that_got_no_row_is_named(self):
		before, after = {"tabSale": 0, "tabGun": 4}, {"tabSale": 2, "tabGun": 4}
		self.assertEqual(seed.missing(before, after, ("Sale", "Gun", "Return")), ["Gun", "Return"])

	def test_the_list_names_modules_of_this_tree(self):
		apps = Path(__file__).resolve().parents[2] / "apps"
		listed = seed.listed(seed.LIST.read_text())
		self.assertEqual([m for m in listed if m not in pt.discover(apps, ["ffl_core", "ffl_integrations", "ffl_woo_sync"])], [])
		for name in seed.KEEP:
			module, _, cls = name.rpartition(".")
			with self.subTest(kept=name):
				self.assertIn(module, listed)
				self.assertIn(f"\nclass {cls}(", (apps / module.split(".")[0] / Path(*module.split("."))).with_suffix(".py").read_text())

	def test_only_a_kept_class_commits_where_the_framework_rolls_back(self):
		ran = []

		def _rollback_db():
			ran.append("rollback")

		db = types.SimpleNamespace(commit=lambda: ran.append("commit"))
		add = vars(unittest.TestCase)["addClassCleanup"]
		with mock.patch.object(unittest.TestCase, "addClassCleanup", add), \
			mock.patch.dict(sys.modules, {"frappe": types.SimpleNamespace(db=db)}):
			pw.keep_writes({"a.tests.test_x.Kept"})
			for name in ("Kept", "Other"):
				case = type(name, (unittest.TestCase,), {"__module__": "a.tests.test_x"})
				case.addClassCleanup(_rollback_db)
				case.addClassCleanup(ran.append, "settings restored")
				case.doClassCleanups()
		self.assertEqual(ran, ["settings restored", "commit", "settings restored", "rollback"])


class Shards(unittest.TestCase):
	"""`parallel_tests.py plan`: the shards a CI run splits the suite into."""

	def apps(self, root, counts):
		for module, n in counts.items():
			app, *rest = module.split(".")
			path = Path(root, app, app, *rest).with_suffix(".py")
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text("".join(f"def test_{i}(): pass\n" for i in range(n)))

	def plan(self, root, *args):
		import contextlib
		import io
		import json
		out = io.StringIO()
		with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": ""}), contextlib.redirect_stdout(out):
			self.assertEqual(pt.plan_main(["--apps-dir", root, "--apps", "a b", *args]), 0)
		line = [x for x in out.getvalue().splitlines() if x.startswith("legs=")]
		return json.loads(line[0][len("legs="):])

	def test_every_module_runs_in_exactly_one_shard_and_other_legs_once(self):
		counts = {f"a.tests.test_m{i}": i + 1 for i in range(10)}
		counts.update({"b.tests.test_x": 4, "b.doctype.thing.test_thing": 2})
		with tempfile.TemporaryDirectory() as root:
			self.apps(root, counts)
			legs = self.plan(root, "--shards", "3", "--legs", '[{"suite":"core"},{"suite":"extensions"}]')
		core = [leg for leg in legs if leg["suite"] == "core"]
		self.assertEqual([leg["shard"] for leg in core], [1, 2, 3])
		self.assertEqual({leg["shards"] for leg in core}, {3})
		names = [m for leg in core for m in leg["modules"].split()]
		self.assertEqual(sorted(names), sorted(counts))          # complete, no duplicates
		self.assertTrue(all(leg["modules"] for leg in core))
		self.assertEqual([leg for leg in legs if leg["suite"] != "core"], [{"suite": "extensions"}])

	def test_the_split_follows_timings_and_a_modules_subset(self):
		counts = {"a.tests.test_slow": 1, "a.tests.test_fast": 1, "b.tests.test_mid": 1, "b.tests.test_out": 9}
		with tempfile.TemporaryDirectory() as root:
			self.apps(root, counts)
			timings = Path(root, "t.json")
			timings.write_text('{"a.tests.test_slow": 100, "a.tests.test_fast": 1, "b.tests.test_mid": 60}')
			legs = self.plan(root, "--shards", "2", "--timings", str(timings),
				"--modules", "a.tests.test_slow a.tests.test_fast b.tests.test_mid")
		self.assertEqual([leg["modules"] for leg in legs], ["a.tests.test_slow", "a.tests.test_fast b.tests.test_mid"])

	def test_more_shards_than_modules_gives_fewer_shards_never_an_empty_one(self):
		with tempfile.TemporaryDirectory() as root:
			self.apps(root, {"a.tests.test_one": 1, "b.tests.test_two": 1})
			legs = self.plan(root, "--shards", "5", "--timings", str(Path(root, "missing.json")))
		self.assertEqual([(leg["shard"], leg["shards"], leg["modules"]) for leg in legs],
			[(1, 2, "a.tests.test_one"), (2, 2, "b.tests.test_two")])

	def test_a_shard_with_no_modules_is_refused(self):
		with self.assertRaises(SystemExit):
			pt.shard_legs([{"suite": "core"}], [["m"], []])
		with self.assertRaises(SystemExit):
			pt.shard_legs([{"suite": "core"}], [])


class Totals(unittest.TestCase):
	def worker(self, run=10, failures=None, errors=None, crash=None):
		return {"tests_run": run, "failure_counts": failures or {}, "error_counts": errors or {}, "crash": crash}

	def test_sums_every_worker(self):
		first = [self.worker(run=10, failures={"a": 2}), self.worker(run=5, errors={"b": 1, "c": 3})]
		self.assertEqual(pt.totals(first, []), (15, 2, 4))

	def test_an_excused_module_is_not_counted_as_failing(self):
		first = [self.worker(failures={"a": 2}, errors={"a": 1, "b": 1})]
		self.assertEqual(pt.totals(first, ["a"]), (10, 0, 1))

	def test_an_unlisted_flaky_module_counts_as_failing(self):
		# main() passes only verdict's listed `flaky`, never `unlisted`, as excused.
		first = [self.worker(failures={"a": 2}, errors={"b": 1}), self.worker(failures={"c": 1})]
		reruns = {m: {"tests_run": 3} for m in ("a", "b", "c")}
		for r, failed in zip(first, (["a", "b"], ["c"])):
			r["failed_modules"] = failed
		_, flaky, unlisted, _, _ = pt.verdict(first, reruns, known={"b": "https://x/1"})
		self.assertEqual((flaky, unlisted), (["b"], ["a", "c"]))
		self.assertEqual(pt.totals(first, flaky), (20, 3, 0))

	def test_a_crashed_worker_is_one_error(self):
		self.assertEqual(pt.totals([self.worker(run=0, crash="ImportError")], []), (0, 0, 1))

	def test_a_worker_result_from_before_the_counts_existed_reads_as_clean(self):
		self.assertEqual(pt.totals([{"tests_run": 7}], []), (7, 0, 0))


class Verdict(unittest.TestCase):
	KNOWN = {"m": "https://github.com/o/r/issues/1"}

	def worker(self, failed=(), run=10, crash=None, site="s"):
		return {"site": site, "tests_run": run, "failed_modules": list(failed), "crash": crash}

	def test_green(self):
		self.assertEqual(pt.verdict([self.worker(), self.worker()], {}), (True, [], [], [], []))

	def test_a_listed_module_that_passes_alone_is_flaky_not_fatal(self):
		ok, flaky, unlisted, broken, _ = pt.verdict([self.worker(failed=["m"])], {"m": self.worker()}, self.KNOWN)
		self.assertEqual((ok, flaky, unlisted, broken), (True, ["m"], [], []))

	def test_an_unlisted_module_that_passes_alone_fails_the_run(self):
		ok, flaky, unlisted, broken, _ = pt.verdict([self.worker(failed=["m"])], {"m": self.worker()})
		self.assertEqual((ok, flaky, unlisted, broken), (False, [], ["m"], []))

	def test_listed_and_unlisted_together_fail_the_run_and_keep_them_apart(self):
		first = [self.worker(failed=["m"]), self.worker(failed=["n"])]
		ok, flaky, unlisted, broken, _ = pt.verdict(first, {"m": self.worker(), "n": self.worker()}, self.KNOWN)
		self.assertEqual((ok, flaky, unlisted, broken), (False, ["m"], ["n"], []))

	def test_a_listed_module_that_passes_first_time_is_fine(self):
		self.assertEqual(pt.verdict([self.worker()], {}, self.KNOWN), (True, [], [], [], []))

	def test_a_listed_module_that_fails_again_is_fatal(self):
		ok, flaky, unlisted, broken, _ = pt.verdict([self.worker(failed=["m"])], {"m": self.worker(failed=["m"])}, self.KNOWN)
		self.assertEqual((ok, flaky, unlisted, broken), (False, [], [], ["m"]))

	def test_a_module_that_fails_again_is_fatal(self):
		ok, flaky, unlisted, broken, _ = pt.verdict([self.worker(failed=["m"])], {"m": self.worker(failed=["m"])})
		self.assertEqual((ok, flaky, unlisted, broken), (False, [], [], ["m"]))

	def test_a_rerun_that_ran_nothing_does_not_count_as_a_pass(self):
		ok, _, _, broken, _ = pt.verdict([self.worker(failed=["m"])], {"m": self.worker(run=0)}, self.KNOWN)
		self.assertEqual((ok, broken), (False, ["m"]))

	def test_a_crashed_worker_fails_the_run(self):
		ok, _, _, _, notes = pt.verdict([self.worker(crash="ImportError"), self.worker()], {})
		self.assertFalse(ok)
		self.assertIn("crashed", notes[0])

	def test_zero_tests_is_red(self):
		ok, _, _, _, notes = pt.verdict([self.worker(run=0), self.worker(run=0)], {})
		self.assertEqual((ok, notes), (False, ["no tests ran at all"]))

	def test_many_failures_are_not_re_run(self):
		failed = [f"m{i}" for i in range(pt.RERUN_LIMIT + 1)]
		ok, flaky, unlisted, broken, notes = pt.verdict([self.worker(failed=failed)], {}, self.KNOWN)
		self.assertEqual((ok, flaky, unlisted, broken), (False, [], [], failed))
		self.assertIn("not flakiness", notes[0])


class KnownFlaky(unittest.TestCase):
	def test_modules_and_links_with_comments_and_blank_lines(self):
		text = "# header\n\na.tests.test_x  https://github.com/o/r/issues/7   # races the clock\n" \
			"b.tests.test_y https://github.com/o/r/issues/8\n"
		self.assertEqual(pt.parse_known_flaky(text), {
			"a.tests.test_x": "https://github.com/o/r/issues/7",
			"b.tests.test_y": "https://github.com/o/r/issues/8",
		})

	def test_a_hash_inside_a_link_is_part_of_the_link(self):
		text = "a.tests.test_x https://github.com/o/r/issues/7#issuecomment-123  # see the comment\n" \
			"  # indented comment\n#a.tests.test_off https://github.com/o/r/issues/9\n" \
			"b.tests.test_y https://github.com/o/r/issues/8\t# tab before the comment\n"
		self.assertEqual(pt.parse_known_flaky(text), {
			"a.tests.test_x": "https://github.com/o/r/issues/7#issuecomment-123",
			"b.tests.test_y": "https://github.com/o/r/issues/8",
		})

	def test_an_entry_without_an_issue_link_is_refused(self):
		for line in ("a.tests.test_x", "a.tests.test_x see issue 7", "a.tests.test_x issues/7"):
			with self.subTest(line=line), self.assertRaises(SystemExit) as caught:
				pt.parse_known_flaky(f"# ok\n{line}\n")
			self.assertIn("line 2", str(caught.exception))

	def test_the_shipped_file_parses(self):
		pt.parse_known_flaky(pt.KNOWN_FLAKY.read_text())


class Attribution(unittest.TestCase):
	"""A TestCase imported into another test module runs there too; its failures
	belong to the module that loaded it, not the one that defines it."""

	def setUp(self):
		import types

		self.base = types.ModuleType("app.tests.test_base")

		class Base(unittest.TestCase):
			def test_shared(self):
				pass

		Base.__module__, Base.__qualname__ = self.base.__name__, "Base"  # as if defined at module level
		self.base.Base = Base
		self.legs = types.ModuleType("app.tests.test_legs")
		self.legs.Base = Base  # `from app.tests.test_base import Base`

		class Legs(Base):
			def test_own(self):
				pass

		Legs.__module__, Legs.__qualname__ = self.legs.__name__, "Legs"
		self.legs.Legs = Legs
		self.sources = __import__("collections").defaultdict(set)
		self.restore = pw.tag_loads(self.sources)
		self.addCleanup(self.restore)

	def loaded(self, module):
		return list(pw.iter_tests(unittest.TestLoader().loadTestsFromModule(module)))

	def test_an_imported_class_is_charged_to_the_module_that_loaded_it(self):
		modules = ["app.tests.test_legs"]
		tests = self.loaded(self.legs)
		self.assertEqual(len(tests), 3)  # Base.test_shared, Legs.test_own, Legs.test_shared
		for test in tests:
			self.assertEqual(pw.modules_of(test, modules, self.sources), {"app.tests.test_legs"})

	def test_a_class_setup_error_goes_to_every_module_that_loaded_the_class(self):
		self.loaded(self.base)
		self.loaded(self.legs)
		holder = unittest.suite._ErrorHolder("setUpClass (app.tests.test_base.Base)")
		self.assertEqual(pw.modules_of(holder, ["app.tests.test_base", "app.tests.test_legs"], self.sources),
			{"app.tests.test_base", "app.tests.test_legs"})

	def test_module_setup_errors_fall_back_to_the_module_name_and_unknowns_to_a_question_mark(self):
		holder = unittest.suite._ErrorHolder("setUpModule (app.tests.test_legs)")
		self.assertEqual(pw.modules_of(holder, ["app.tests.test_legs"], self.sources), {"app.tests.test_legs"})
		self.assertEqual(pw.modules_of(unittest.suite._ErrorHolder("mystery"), ["app.tests.test_legs"], self.sources), {"?"})


if __name__ == "__main__":
	unittest.main()
