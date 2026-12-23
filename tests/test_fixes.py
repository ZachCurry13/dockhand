"""One test for each bug found in the audit of 0.9.5. Each of these failed before its fix. No network, no NAS."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from dockhand import (apps, ask, companions, compose, control, manage, net, nightly, progress,  # noqa: E402
                      questions, registry, settings, source, truenas, updater, updates, versions)


def quiet():
    return contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())


class Patch:
    """Swap module attributes for the length of one test, then put every one of them back."""

    def __init__(self, test):
        self.saved = []
        test.addCleanup(self.undo)
        test.addCleanup(ask._said.clear)

    def set(self, obj, **names):
        for name, value in names.items():
            self.saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, value)

    def undo(self):
        for obj, name, value in reversed(self.saved):
            setattr(obj, name, value)


class ProgressTests(unittest.TestCase):
    def test_midclt_bar_codes_never_reach_the_screen(self):
        script = ("import sys\nsys.stderr.write('\\n')\n"
                  "for m, p in (('Starting x', 20), ('Started x', 100)):\n"
                  "    sys.stderr.write('\\033[2K\\033[A\\033[2K\\r' + f'Status: {m}\\n' + 'Total Progress: [####____] %d.00%%' % p)\n"
                  "sys.stderr.write('\\n'); print('null')")
        out = io.StringIO()
        progress.run_job([sys.executable, "-c", script], 10, out)
        self.assertNotIn("\x1b", out.getvalue())  # a cursor-up code erased the line above
        self.assertIn("Status: Started x 100.00%", out.getvalue())


class ComposeTests(unittest.TestCase):
    def test_typed_values_stay_exactly_as_typed(self):
        as_map = "services:\n  a:\n    image: x\n    environment:\n      PW: ${PW}\n"
        as_list = "services:\n  a:\n    image: x\n    environment:\n      - PW=${PW}\n"
        for pw in ("0123456", "abc #1", "p: q", "@abc", "yes", "*star", "{x", "12:30:45", "1_000", "&a", "it's \"x\""):
            for text in (as_map, as_list):
                with self.subTest(pw=pw, text=text[-12:]):
                    spec = compose.to_spec("a", compose.load_filled(text, {"PW": pw})["a"])
                    self.assertEqual(spec["env"]["PW"], pw)

    def test_defaults_and_empty_values_still_work_like_compose(self):
        text = "services:\n  a:\n    image: x\n    environment:\n      A: ${A:-d}\n      B: ${B}\n      C: ${C:-d}\n    ports: ['${P:-1}:80']\n"
        spec = compose.to_spec("a", compose.load_filled(text, {"B": "", "C": "", "P": "8"})["a"])
        self.assertEqual((spec["env"], spec["ports"]), ({"A": "d", "B": "", "C": "d"}, [(8, 80, "tcp")]))

    def test_the_plus_forms_of_compose_variables(self):
        text = "a: ${X+yes} ${X:+yes} ${Y-d} ${Y+z}"
        self.assertEqual(compose.substitute(text, {}), "a:   d ")  # nothing set: only the default shows
        self.assertEqual(compose.substitute(text, {"X": "v", "Y": ""}), "a: yes yes  z")  # Y is set, but empty
        self.assertEqual(compose.substitute("${X:+yes}", {"X": ""}), "")  # the colon form wants a value too
        self.assertEqual(compose.variables_without_default("${A+t} ${B-d} ${C} $D"), ["C", "D"])  # no questions for A, B

    def test_a_loopback_port_is_flagged_as_opened_to_the_whole_network(self):
        skipped = compose.to_spec("a", {"image": "x", "ports": ["127.0.0.1:3000:3000"]})["skipped"]
        self.assertIn("anyone on your network can reach it", skipped[0])

    def test_small_unquoted_ports_are_text_not_base_60_numbers(self):
        got = compose.load_services("services:\n  a:\n    image: x\n    ports:\n      - 53:53\n      - 2222:22\n")["a"]
        self.assertEqual(compose.to_spec("a", got)["ports"], [(53, 53, "tcp"), (2222, 22, "tcp")])

    def test_digest_pinned_main_image_is_looked_up_by_its_tag(self):
        patch, asked = Patch(self), []
        patch.set(registry, tag_exists=lambda repo, tag: asked.append((repo, tag)) or True)
        svc = {"image": "ghcr.io/o/app:1.2@sha256:" + "a" * 64}
        source.use_published_image("app", svc, ("o", "app"))  # used to stop with "pinned by digest"
        self.assertEqual(asked, [("ghcr.io/o/app", "1.2")])

    def test_port_ranges_are_named_and_skipped_not_fatal(self):
        spec = compose.to_spec("a", {"image": "x", "ports": ["8000-8010:8000-8010", "80:80"]})
        self.assertEqual(spec["ports"], [(80, 80, "tcp")])
        self.assertTrue(any("port range 8000-8010" in s for s in spec["skipped"]))

    def test_nas_system_paths_are_not_turned_into_app_folders(self):
        spec = compose.to_spec("a", {"image": "x", "volumes": [
            "/etc/localtime:/etc/localtime:ro", "/proc:/host/proc:ro", "/var/run/docker.sock:/var/run/docker.sock",
            "./data:/data", "/path/to/media:/media"]})
        self.assertEqual([v["target"] for v in spec["volumes"]], ["/data", "/media"])
        self.assertTrue(any("TZ" in n for n in spec["notes"]))
        self.assertEqual(len(spec["skipped"]), 2)  # /proc and the Docker socket

    def test_a_vpn_network_mode_is_flagged_so_traffic_isnt_silently_unprotected(self):
        for mode in ("service:gluetun", "container:vpn", "none"):
            self.assertTrue(any("network mode" in s for s in compose.to_spec("q", {"image": "x", "network_mode": mode})["skipped"]))
        self.assertEqual(compose.to_spec("q", {"image": "x", "network_mode": "bridge"})["skipped"], [])

    def test_true_and_false_typed_as_text(self):
        spec = compose.to_spec("a", {"image": "x", "privileged": "false", "tty": "true", "stdin_open": "no"})
        self.assertEqual((spec["skipped"], spec["tty"], spec["stdin"]), ([], True, False))


class CompanionTests(unittest.TestCase):
    def test_what_a_service_needs_comes_first_and_what_needs_the_app_is_left_out(self):
        services = compose.load_services("services:\n  worker: {image: w, depends_on: [cache]}\n  cache: {image: redis}\n"
                                         "  app: {image: a, depends_on: [worker]}\n  proxy: {image: nginx, depends_on: [app]}\n"
                                         "  loop1: {image: l, depends_on: [loop2]}\n  loop2: {image: l, depends_on: [loop1]}\n")
        self.assertEqual(companions.find(services, "app"), ["cache", "worker"])
        self.assertEqual(companions.find(services, "loop1"), ["loop2"])  # a cycle ends

    def test_companion_names_are_valid_truenas_app_names(self):
        name = companions.app_name("paperless", "Paperless_DB")
        self.assertEqual((name, truenas.check_app_name(name)), ("paperless-paperless-db", None))
        joined = {"networks": [{"name": "dockhand-paperless"}]}
        self.assertEqual(companions.part_of(name, joined), "paperless")

    def test_resumed_install_reuses_values_the_database_holds_under_other_names(self):
        with open(os.path.join(HERE, "fixtures", "immich.yml")) as f:
            services = compose.load_services(f.read())
        kept = {"immich-database": {"POSTGRES_PASSWORD": "first", "POSTGRES_USER": "u", "POSTGRES_INITDB_ARGS": "x"}}
        self.assertEqual(companions.known_variables("immich", kept, services), {"DB_PASSWORD": "first", "DB_USERNAME": "u"})


class UpdateTests(unittest.TestCase):
    def fakes(self, state, fail=True):
        patch, sent = Patch(self), []

        def update_app(name, values, sleep=None):
            if fail:
                raise truenas.TrueNASError("Failed 'up' action for 'kuma' app")
            return state
        patch.set(truenas, midclt=lambda m, *p, **kw: sent.append(m), update_app=update_app,
                  app_state=lambda name: state, wait_running=lambda name: "RUNNING", dataset_exists=lambda d: True)
        patch.set(settings, load=lambda: None)
        patch.set(ask, yes=lambda q, d=False: True)
        return sent

    BEFORE = {"storage": [{"type": "host_path", "host_path_config": {"path": "/mnt/tank/apps/kuma"}}]}

    def test_update_truenas_fails_half_way_the_way_back_is_offered(self):
        sent = self.fakes("STOPPED")  # the new settings are saved but the app doesn't start
        with quiet()[0]:
            kept = updates.save("kuma", {"new": 1}, self.BEFORE, snapshot=True)
        self.assertFalse(kept)
        self.assertEqual(sent, ["pool.snapshot.create", "app.update", "app.stop", "pool.snapshot.rollback", "app.start"])

    def test_update_truenas_refuses_and_the_app_still_runs_nothing_is_rolled_back(self):
        sent = self.fakes("RUNNING")
        with quiet()[0]:
            self.assertFalse(updates.save("kuma", {"new": 1}, self.BEFORE, snapshot=True))
        self.assertEqual(sent, ["pool.snapshot.create"])

    def test_latest_app_rollback_sends_no_empty_settings(self):
        sent = self.fakes("STOPPED")
        with quiet()[0]:
            updates.restore("a", None, ["tank/apps/a@s"])
        self.assertEqual(sent, ["app.stop", "pool.snapshot.rollback", "app.start"])

    def test_pull_that_fails_on_a_running_app_leaves_it_alone(self):
        sent = self.fakes("RUNNING")
        Patch(self).set(truenas, midclt=lambda m, *p, **kw: (_ for _ in ()).throw(truenas.TrueNASError("503"))
                        if m == "app.pull_images" else {"storage": []})
        with quiet()[0]:
            self.assertFalse(updates.pull("a"))
        self.assertEqual(sent, [])

    def test_an_app_named_like_a_shared_folder_never_takes_the_folder_with_it(self):
        patch = Patch(self)
        patch.set(truenas, dataset_exists=lambda d: True)
        patch.set(settings, load=lambda: {"folders": {"music": "/mnt/tank/media/music"}})
        shared = {"storage": [{"type": "host_path", "host_path_config": {"path": "/mnt/tank/media/music"}}]}
        own = {"storage": [{"type": "host_path", "host_path_config": {"path": "/mnt/tank/apps/music/config"}}]}
        self.assertEqual(updates.app_datasets("music", shared), [])  # a rollback would rewind your whole music folder
        self.assertEqual(updates.app_datasets("music", own), ["tank/apps/music"])


class WaitTests(unittest.TestCase):
    def test_slow_start_is_waited_for_not_stopped(self):
        patch, sent, slept = Patch(self), [], []
        patch.set(truenas, midclt=lambda m, *p, **kw: sent.append(m),
                  app_state=lambda n: "DEPLOYING" if sum(slept) < 120 else "RUNNING")
        self.assertEqual(truenas.update_app("a", {}, sleep=slept.append), "RUNNING")
        self.assertEqual(sent, ["app.update"])  # no app.stop while it migrates its database

    def test_an_app_that_dies_seconds_after_starting_is_not_called_running(self):
        patch, seen = Patch(self), iter(["RUNNING"])
        patch.set(truenas, app_state=lambda n: next(seen, "STOPPED"))
        self.assertEqual(truenas.wait_running("a", sleep=lambda s: None), "STOPPED")
        patch.set(truenas, app_state=lambda n: "RUNNING")
        slept = []
        self.assertEqual(truenas.wait_running("a", sleep=slept.append), "RUNNING")
        self.assertEqual(slept, [15])  # one settle check, then done


class NightlyTests(unittest.TestCase):
    SNAPS = [{"id": f"p/a@dockhand-202612{d:02d}-030000", "dataset": "p/a", "snapshot_name": f"dockhand-202612{d:02d}-030000"}
             for d in range(1, 10)]
    APPS = [{"name": n, "custom": True, "image_update": True, "state": "RUNNING"} for n in ("a", "b")]

    def setUp(self):
        self.patch, self.calls = Patch(self), []
        self.patch.set(nightly, RESULT=os.path.join(tempfile.mkdtemp(), "nightly.json"))
        self.patch.set(truenas, dataset_exists=lambda d: True, wait_running=lambda n: "RUNNING", app_state=lambda n: "RUNNING")
        self.patch.set(settings, load=lambda: None)

    def midclt(self, pull_error=None, delete_error=None):
        def midclt(m, *p, **kw):
            self.calls.append((m,) + p)
            if m == "app.config":
                return {"image": {"tag": "latest"}, "storage": [{"type": "host_path", "host_path_config": {"path": f"/mnt/p/{p[0]}"}}]}
            if m == "pool.snapshot.query":
                return self.SNAPS
            if m == "pool.snapshot.delete" and delete_error:
                raise truenas.TrueNASError(delete_error)
            if m == "app.pull_images" and pull_error:
                raise truenas.TrueNASError(pull_error)
        self.patch.set(truenas, midclt=midclt)

    def run_it(self, **kw):
        out, err = quiet()
        with out, err as e:
            return nightly.run(self.APPS, **kw), e.getvalue()

    def test_one_snapshot_that_cant_be_deleted_doesnt_stop_the_night(self):
        self.midclt(delete_error="dataset is busy")
        done, _ = self.run_it()
        self.assertEqual([c[1] for c in self.calls if c[0] == "app.pull_images"], ["a", "b"])
        self.assertEqual(done["pruned"], 0)
        self.assertTrue(os.path.exists(nightly.RESULT))  # yesterday's result isn't left showing

    def test_a_registry_outage_is_not_reported_as_apps_not_running(self):
        self.midclt(pull_error="Failed 'pull' action: 503")
        done, err = self.run_it()
        self.assertEqual((done["updated"], done["failed"], done["unchanged"]), ([], [], ["a", "b"]))
        self.assertIn("still runs the old version", err)
        self.assertIn("still on the old version: a, b", nightly.last())

    def test_an_app_that_stays_down_is_a_failure(self):
        self.midclt()
        self.patch.set(truenas, wait_running=lambda n: "STOPPED")
        done, err = self.run_it()
        self.assertEqual(done["failed"], ["a", "b"])
        self.assertIn("a is stopped after its nightly update", err)

    def test_dry_run_changes_nothing_and_writes_no_result(self):
        self.midclt()
        done, _ = self.run_it(dry=True)
        self.assertEqual([c[0] for c in self.calls], ["app.config", "app.config"])
        self.assertFalse(os.path.exists(nightly.RESULT))


class ManageTests(unittest.TestCase):
    def test_a_two_megabyte_error_line_is_still_found(self):
        path = os.path.join(tempfile.mkdtemp(), "log")
        with open(path, "w") as f:
            f.write("[2026/12/20 21:30:39] (ERROR) x - Failed 'up' action for 'fam' app: " + "pulling " * 260000 + "no space left\n")
        errors = manage.lifecycle_errors("fam", path)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].endswith("no space left") and len(errors[0]) < 600)

    def test_only_the_end_of_a_huge_log_is_read(self):
        path = os.path.join(tempfile.mkdtemp(), "log")
        with open(path, "w") as f:
            f.write("[2026/12/01 10:00:00] (ERROR) Failed 'up' action for 'fam' app: old\n" + "filler line\n" * 50
                    + "[2026/12/20 10:00:00] (ERROR) Failed 'up' action for 'fam' app: recent\n")
        Patch(self).set(manage, TAIL_BYTES=300)
        errors = manage.lifecycle_errors("fam", path)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].endswith("recent"))

    def test_logs_doesnt_crash_on_output_that_isnt_text(self):
        patch, seen = Patch(self), []
        patch.set(manage, installed=lambda: [{"name": "a", "state": "RUNNING", "custom": True}],
                  containers=lambda name: ["ix-a-a-1"], lifecycle_errors=lambda name: [])
        patch.set(manage.subprocess, run=lambda cmd, **kw: seen.append(kw) or subprocess.CompletedProcess(cmd, 0, "x", ""))
        with quiet()[0]:
            manage.logs("a")
        self.assertEqual(seen[0]["errors"], "replace")

    def test_dry_run_removes_nothing(self):
        patch, calls = Patch(self), []
        query = [{"name": "fam", "metadata": {"name": "ix-app"}, "state": "RUNNING"}]
        patch.set(truenas, midclt=lambda m, *p, **kw: calls.append(m) or (query if m == "app.query" else {"storage": []}))
        patch.set(ask, yes=lambda q, d=False: self.fail("a dry run must not ask to remove"))
        patch.set(manage.subprocess, run=lambda *a, **k: self.fail("a dry run must not touch Docker"))
        with quiet()[0]:
            manage.remove("fam", dry=True)
        self.assertNotIn("app.delete", calls)

    def test_dry_run_starts_and_stops_nothing(self):
        patch, calls = Patch(self), []
        patch.set(truenas, midclt=lambda m, *p, **kw: calls.append(m))
        patch.set(control, installed=lambda: [{"name": "fam", "custom": True, "state": "RUNNING"}],
                  helpers_of=lambda name, apps_: ["fam-db"])
        with quiet()[0]:
            control.run("restart", "fam", dry=True)
        self.assertEqual(calls, [])


class AppsTests(unittest.TestCase):
    def test_a_variable_with_a_value_can_be_removed(self):
        patch, answers = Patch(self), iter(["MODE", "Remove it"])
        patch.set(ask, choose=lambda q, options, default=None, always=False: next(answers))
        cfg = {"envs": [{"name": "MODE", "value": "old"}, {"name": "KEEP", "value": "1"}]}
        self.assertEqual(apps.edit_env("fam", cfg), ["Env       MODE removed"])
        self.assertEqual(cfg["envs"], [{"name": "KEEP", "value": "1"}])

    def test_a_variable_can_still_be_changed(self):
        patch, answers = Patch(self), iter(["MODE", "Change its value"])
        patch.set(ask, choose=lambda q, options, default=None, always=False: next(answers),
                  ask=lambda q, default="", check=None, always=False: "new")
        cfg = {"envs": [{"name": "MODE", "value": "old"}]}
        self.assertEqual(apps.edit_env("fam", cfg), ["Env       MODE=new"])

    def test_dns_keeps_port_53_for_tcp_and_udp_when_ports_are_edited(self):
        patch = Patch(self)

        def ask_(q, default="", check=None, always=False):
            problem = check(str(default)) if check else None
            self.assertIsNone(problem, problem)  # used to say "port 53 is already used by another app"
            return default
        patch.set(ask, ask=ask_)
        patch.set(truenas, used_ports=lambda: {53, 80}, port_busy=lambda p, proto: False)
        cfg = {"ports": [{"port_number": 53, "container_port": 53, "protocol": "tcp"},
                         {"port_number": 53, "container_port": 53, "protocol": "udp"}]}
        self.assertEqual(apps.edit_ports("dns", cfg), [])

    def test_the_same_number_twice_for_one_protocol_is_still_refused(self):
        patch, problems = Patch(self), []
        patch.set(ask, ask=lambda q, default="", check=None, always=False: problems.append(check("8081")) or "8081")
        questions.pick_ports({"ports": [(8080, 80, "tcp"), (8081, 81, "tcp"), (8081, 81, "udp")]}, set())
        self.assertEqual(problems[0], None)
        self.assertIn("8081/tcp is already used by this app", problems[1])
        self.assertIsNone(problems[2])  # the same number is fine for the other protocol

    def test_list_says_so_when_there_are_no_apps(self):
        Patch(self).set(truenas, midclt=lambda *a, **k: [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            apps.listing()
        self.assertIn("No apps installed yet", out.getvalue())


class UpdaterTests(unittest.TestCase):
    def test_update_says_when_github_cant_be_reached(self):
        from dockhand import __main__ as main
        patch = Patch(self)
        patch.set(net, request=lambda *a, **k: (_ for _ in ()).throw(net.NetError("no network")))
        patch.set(sys, argv=["dockhand", "update"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main.main()
        self.assertIn("Couldn't reach GitHub", out.getvalue())
        self.assertNotIn("newest release", out.getvalue())

    def test_the_updated_copy_keeps_the_executable_bit(self):
        import hashlib
        patch, d = Patch(self), tempfile.mkdtemp()
        path = os.path.join(d, "dockhand.pyz")
        with open(path, "wb") as f:
            f.write(b"old")
        os.chmod(path, 0o755)
        files = {"SHA256SUMS": f"{hashlib.sha256(b'new').hexdigest()}  dockhand.pyz".encode(), "dockhand.pyz": b"new"}
        patch.set(updater, own_file=lambda: path)
        patch.set(updater.net, get=lambda url, accept=None: files[url.rsplit("/", 1)[-1]])
        patch.set(updater.subprocess, run=lambda *a, **k: type("R", (), {"stdout": "dockhand 9.9.9\n"})())
        updater.update(lambda m: None, restart=False, tag="v9.9.9")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o755)


class VersionTests(unittest.TestCase):
    PAGES = {"tags/list?n=1000": (200, {"Link": '</v2/library/x/tags/list?last=b&n=1000>; rel="next"'},
                                  json.dumps({"tags": ["a", "b"]}).encode()),
             "tags/list?n=1000&last=b": (200, {}, json.dumps({"tags": ["18.1", "19.0"]}).encode())}

    def test_every_page_of_tags_is_read_up_to_the_limit(self):
        Patch(self).set(registry, _call=lambda repo, what, accept, method="GET": self.PAGES[what])
        self.assertEqual(registry.tag_pages("x", 5), (["a", "b", "18.1", "19.0"], False))
        self.assertEqual(registry.tag_pages("x", 1), (["a", "b"], True))  # more is left

    def test_a_cut_off_list_asks_github_for_the_newest_release(self):
        patch = Patch(self)
        patch.set(registry, tag_pages=lambda repo, pages=1: (["v1.0.0", "v1.1.0"], True),
                  latest_release=lambda o, r: "v2.0.0", tag_exists=lambda repo, tag: tag == "v2.0.0")
        self.assertEqual(registry.newest_tag("ghcr.io/o/app", "v1.0.0"), ("v2.0.0", "partial"))
        self.assertEqual(registry.newest_tag("postgres", "v1.0.0"), ("v1.1.0", "partial"))  # no GitHub to ask
        patch.set(registry, tag_pages=lambda repo, pages=1: (None, False))
        self.assertEqual(registry.newest_tag("x/y", "1"), (None, None))

    def test_check_doesnt_claim_the_newest_when_it_read_only_part(self):
        patch = Patch(self)
        patch.set(truenas, midclt=lambda m, *p, **kw: {"image": {"repository": "postgres", "tag": "17.1"}})
        patch.set(registry, tag_pages=lambda repo, pages=1: (["17.1"], True))
        text, update = versions.custom_finding({"name": "db", "image_update": False, "state": "RUNNING"})
        self.assertIsNone(update)
        self.assertIn("a newer one may exist", text)

    def test_a_stopped_app_is_not_called_up_to_date(self):
        Patch(self).set(truenas, midclt=lambda m, *p, **kw: {"image": {"repository": "o/r", "tag": "latest"}})
        text, _ = versions.custom_finding({"name": "x", "image_update": False, "state": "STOPPED"})
        self.assertIn("can't tell while the app is stopped", text)


if __name__ == "__main__":
    unittest.main()
