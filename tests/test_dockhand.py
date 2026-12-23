import contextlib
import io
import os
import subprocess
import sys
import tempfile
import json
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from dockhand import access, apps, companions, updates, browse, versions, ask, compose, folders, net, questions, registry, settings, source, truenas, updater  # noqa: E402
from dockhand.compose import ComposeError  # noqa: E402

# Field names of a Custom App made with the TrueNAS 25.10 form (`midclt call app.config <app>`), values left out.
FORM_KEYS = {"TZ", "capabilities", "command", "devices", "disable_builtin_healthcheck", "dns_config",
             "entrypoint", "envs", "host_network", "hostname", "image", "labels", "networks", "notes",
             "portals", "ports", "privileged", "release_name", "resources", "restart_policy", "run_as",
             "run_as_custom_user", "stdin", "storage", "tty"}
FORM_PORT_KEYS = {"bind_mode", "container_port", "host_ips", "port_number", "protocol"}
FORM_STORAGE_KEYS = {"host_path_config", "mount_path", "read_only", "type"}
FORM_IMAGE_KEYS = {"pull_policy", "repository", "tag"}
# ix_volume_config fields from `midclt call catalog.get_app_details ix-app` on TrueNAS 25.10
FORM_IX_VOLUME_KEYS = {"acl_enable", "dataset_name", "acl_entries"}
# resources and tmpfs_config fields from `catalog.get_app_details ix-app` on TrueNAS 25.10
FORM_RESOURCES_KEYS = {"enable_resource_limits", "limits", "gpus"}
FORM_LIMITS_KEYS = {"cpus", "memory"}
FORM_GPUS_KEYS = {"use_all_gpus", "kfd_device_exists", "nvidia_gpu_selection"}
FORM_TMPFS_KEYS = {"size"}

SAMPLE = """
services:
  web:
    image: ghcr.io/acme/web:${TAG:-1.2.3}
    user: "0:0"
    privileged: true
    ports: ["127.0.0.1:8080:80", "53:53/udp", {target: 9000, published: 9001}]
    volumes:
      - ./config:/config
      - data:/data:ro
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      - PUID=1000
      - DB_PASSWORD=changeme
      - EMPTY
    command: serve --port 80
volumes:
  data:
"""


class ComposeTests(unittest.TestCase):
    def spec(self, text=SAMPLE):
        services = compose.load_services(compose.substitute(text, {}))
        return compose.to_spec("web", services["web"])

    def test_image_and_default_variable(self):
        s = self.spec()
        self.assertEqual((s["repository"], s["tag"]), ("ghcr.io/acme/web", "1.2.3"))

    def test_split_image(self):
        self.assertEqual(compose.split_image("nginx"), ("nginx", "latest"))
        self.assertEqual(compose.split_image("reg:5000/a/b"), ("reg:5000/a/b", "latest"))
        self.assertEqual(compose.split_image("reg:5000/a/b:2"), ("reg:5000/a/b", "2"))
        with self.assertRaises(ComposeError):
            compose.split_image("a/b@sha256:abc")

    def test_ports(self):
        self.assertEqual(self.spec()["ports"], [(8080, 80, "tcp"), (53, 53, "udp"), (9001, 9000, "tcp")])
        self.assertEqual(compose.parse_port("3000"), (None, 3000, "tcp"))
        for bad in ("8000-8010:8000-8010", "99999:80", "80/sctp"):
            with self.assertRaises(ComposeError):
                compose.parse_port(bad)

    def test_volumes_skip_docker_socket(self):
        s = self.spec()
        self.assertEqual([(v["source"], v["target"], v["read_only"]) for v in s["volumes"]],
                         [("./config", "/config", False), ("data", "/data", True)])
        self.assertTrue(any("Docker socket" in x for x in s["skipped"]))
        self.assertTrue(any("privileged" in x for x in s["skipped"]))
        self.assertTrue(any("root" in x for x in s["notes"]))

    def test_env_and_command(self):
        s = self.spec()
        self.assertEqual(s["env"], {"PUID": "1000", "DB_PASSWORD": "changeme", "EMPTY": ""})
        self.assertEqual(s["command"], ["serve", "--port", "80"])

    def test_variables(self):
        text = "a: ${A}\nb: ${B:-x}\nc: $C\nd: $$D\ne: ${E:-}"
        self.assertEqual(compose.variables_without_default(text), ["A", "C"])
        self.assertEqual(compose.substitute(text, {"A": "1", "C": "3"}), "a: 1\nb: x\nc: 3\nd: $D\ne: ")
        self.assertEqual(compose.substitute("${X:-d}", {"X": ""}), "d")
        req = "p: ${P:?set P}\nq: ${Q?x}\nr: ${R:-y}"
        self.assertEqual(compose.variables_without_default(req), ["P", "Q"])
        self.assertEqual(compose.required_variables(req), {"P", "Q"})
        self.assertEqual(compose.substitute(req, {"P": "s"}), "p: s\nq: \nr: y")

    def test_variables_only_from_carried_parts(self):
        services = {"db": {"image": "pg:${TAG}", "healthcheck": {"test": "pg_isready -U ${USER}"}}}
        self.assertEqual(compose.variables_without_default(compose.carried_text(services, "db")), ["TAG"])

    def test_bind_address_is_flagged(self):
        s = compose.to_spec("db", {"image": "pg", "ports": ["127.0.0.1:5432:5432", "80:80",
                                                             {"target": 1, "published": 2, "host_ip": "10.0.0.1"}]})
        self.assertEqual(sum("bind address" in x for x in s["skipped"]), 2)
        self.assertEqual(s["ports"][0], (5432, 5432, "tcp"))

    def test_needs_are_what_a_service_depends_on_and_not_the_reverse(self):
        services = {"app": {"depends_on": ["db", "redis"]}, "db": {}, "redis": {}, "solo": {}}
        self.assertEqual(compose.needs(services, "app"), ["db", "redis"])
        self.assertEqual(compose.needs({"a": {"depends_on": {"b": {"condition": "x"}}}, "b": {}}, "a"), ["b"])
        self.assertEqual(compose.needs(services, "solo"), [])
        self.assertEqual(compose.needs(services, "db"), [])  # app needs db, not the other way round

    def test_profiles_digest_and_hardening(self):
        services = {"app": {"image": "a"}, "extra": {"image": "b", "profiles": ["debug"], "depends_on": ["app"]}}
        self.assertEqual(list(compose.active(services)), ["app"])
        self.assertEqual(compose.needs(compose.active(services), "app"), [])
        s = compose.to_spec("db", {"image": "valkey/valkey:9@sha256:abc", "security_opt": ["no-new-privileges:true"]})
        self.assertEqual((s["repository"], s["tag"], s["skipped"]), ("valkey/valkey", "9", []))
        self.assertEqual(len(s["notes"]), 2)
        self.assertTrue(compose.to_spec("x", {"image": "a", "security_opt": ["seccomp:unconfined"]})["skipped"])

    def test_build_from_source_refused(self):
        with self.assertRaises(ComposeError):
            compose.to_spec("app", {"build": "."})


class TrueNASTests(unittest.TestCase):
    def values(self):
        s = compose.to_spec("web", compose.load_services(compose.substitute(SAMPLE, {}))["web"])
        return truenas.build_values(s, tz="UTC", uid=568, gid=568, ports=[(8080, 80, "tcp")],
                                    storage=[("/mnt/p/appdata/web/config", "/config", False)],
                                    env={"PUID": "568"})

    def test_values_use_form_field_names(self):
        v = self.values()
        self.assertLessEqual(set(v), FORM_KEYS)
        self.assertEqual(set(v["image"]), FORM_IMAGE_KEYS)
        self.assertEqual(set(v["ports"][0]), FORM_PORT_KEYS)
        self.assertEqual(set(v["storage"][0]), FORM_STORAGE_KEYS)
        self.assertFalse(v["privileged"])
        self.assertEqual(v["run_as"], {"user": 568, "group": 568})
        self.assertTrue(v["run_as_custom_user"])

    def test_payload(self):
        p = truenas.payload("web", {})
        self.assertEqual((p["catalog_app"], p["train"]), ("ix-app", "stable"))

    def test_name_and_path_checks(self):
        self.assertIsNone(truenas.check_app_name("my-app2"))
        for bad in ("My-App", "-x", "x-", "a" * 41, "a b"):
            self.assertIsNotNone(truenas.check_app_name(bad))
        self.assertIsNone(truenas.check_host_path("/mnt/pool/appdata/x"))
        for bad in ("/etc/x", "/mnt/pool", "/mnt/pool/../etc", "/mnt/p/a\nb"):
            self.assertIsNotNone(truenas.check_host_path(bad))

    def test_make_folders_only_chowns_new(self):
        with tempfile.TemporaryDirectory() as d:
            existing = os.path.join(d, "old")
            os.mkdir(existing)
            calls = []
            real_chown, real_exists = os.chown, truenas.dataset_exists
            os.chown, truenas.dataset_exists = (lambda p, u, g: calls.append(p)), (lambda n: False)
            try:
                truenas.make_folders([existing, os.path.join(d, "new", "config")], 568, 568)
            finally:
                os.chown, truenas.dataset_exists = real_chown, real_exists
            self.assertEqual(calls, [os.path.join(d, "new"), os.path.join(d, "new", "config")])


class StorageAndSettingsTests(unittest.TestCase):
    def test_storage_items(self):
        ix = truenas.storage_item("ix:config", "/config", False)
        self.assertEqual((ix["type"], ix["ix_volume_config"]["dataset_name"]), ("ix_volume", "config"))
        self.assertLessEqual(set(ix["ix_volume_config"]), FORM_IX_VOLUME_KEYS)
        host = truenas.storage_item("/mnt/p/a", "/data", True)
        self.assertEqual(set(host), FORM_STORAGE_KEYS)
        self.assertEqual(host["host_path_config"]["path"], "/mnt/p/a")

    def test_settings_round_trip_and_damage(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "settings.json")
            self.assertIsNone(settings.load(path))
            good = {"storage": "datasets", "parent": "fast/config", "uid": 568, "gid": 568}
            settings.save(good, path)
            self.assertEqual(settings.load(path), {**good, "format": settings.FORMAT})
            with open(path, "w") as f:
                f.write("{not json")
            with self.assertRaises(settings.SettingsError):
                settings.load(path)
            with open(path) as f:
                self.assertEqual(f.read(), "{not json")  # left as it was

    def test_settings_check(self):
        self.assertIsNone(settings.check({"storage": "ixvolume", "uid": 568, "gid": 568}))
        for bad in ({"storage": "x", "uid": 1, "gid": 1},
                    {"storage": "datasets", "parent": "/mnt/a", "uid": 1, "gid": 1},
                    {"storage": "datasets", "parent": "a/../b", "uid": 1, "gid": 1},
                    {"storage": "ixvolume", "uid": "568", "gid": 568}):
            self.assertIsNotNone(settings.check(bad), bad)


class MidcltTests(unittest.TestCase):
    def test_job_flag_and_arguments(self):
        import subprocess
        seen = []

        class Done:
            returncode, stdout, stderr = 0, "progress text\n{\"ok\": true}\n", ""
        real = subprocess.run
        subprocess.run = lambda cmd, **kw: seen.append(cmd) or Done()
        try:
            result = truenas.midclt("app.create", {"app_name": "x"}, job=True)
        finally:
            subprocess.run = real
        # midclt reads "-job" as -j -o -b and refuses it; the job flag is -j
        self.assertEqual(seen[0], ["midclt", "call", "-j", "app.create", '{"app_name": "x"}'])
        self.assertEqual(result, {"ok": True})


class ParentPickTests(unittest.TestCase):
    def test_top_datasets_hides_system_ones(self):
        real = truenas.midclt
        truenas.midclt = lambda *a, **k: [{"id": i} for i in (
            "fast", "fast/config", "fast/config/someapp", "fast/.ix-apps", "bulk", "bulk/media", "bulk/ix-applications")]
        try:
            self.assertEqual(truenas.top_datasets(), ["bulk", "bulk/media", "fast", "fast/config"])
        finally:
            truenas.midclt = real

    def test_pick_parent_defaults_to_config(self):
        from dockhand import ask, questions
        real_top, real_ask = truenas.top_datasets, ask.ask
        truenas.top_datasets = lambda: ["fast", "fast/config", "bulk", "bulk/media"]
        ask.ask = lambda q, default="", check=None, **kw: default  # press Enter
        try:
            self.assertEqual(questions.pick_parent(False, ""), "fast/config")
            self.assertEqual(questions.pick_parent(False, "bulk/media"), "bulk/media")
        finally:
            truenas.top_datasets, ask.ask = real_top, real_ask


class PortTests(unittest.TestCase):
    def test_port_busy(self):
        import socket
        with socket.socket() as s:
            s.bind(("0.0.0.0", 0))
            s.listen()
            port = s.getsockname()[1]
            self.assertTrue(truenas.port_busy(port, "tcp"))
        self.assertFalse(truenas.port_busy(port, "tcp"))


class LinkTests(unittest.TestCase):
    def test_parse_link(self):
        self.assertEqual(net.parse_link("https://github.com/a/b"), ("a", "b", None, None))
        self.assertEqual(net.parse_link("github.com/a/b.git"), ("a", "b", None, None))
        self.assertEqual(net.parse_link("https://github.com/a/b/blob/main/docs%2Fx.yml"), ("a", "b", "main", "docs/x.yml"))
        self.assertEqual(net.parse_link("https://raw.githubusercontent.com/a/b/v1/c.yml"), ("a", "b", "v1", "c.yml"))
        for bad in ("https://gitlab.com/a/b", "https://github.com/a", "https://github.com/a;rm/b",
                    "https://github.com/a/b/blob/main/../../x"):
            with self.assertRaises(net.NetError):
                net.parse_link(bad)

    def test_compose_names(self):
        for ok in ("docker-compose.yml", "compose.yaml", "docker-compose.prod.yml", "compose-dev.yml"):
            self.assertTrue(net.COMPOSE_RE.match(ok), ok)
        self.assertFalse(net.COMPOSE_RE.match("composer.json"))
        files = ["e2e/docker-compose.yml", "docker/docker-compose.dev.yml", "docker/docker-compose.yml", "test/compose.yaml"]
        self.assertEqual(sorted(files, key=lambda p: (bool(net.SIDE_RE.search(p)), p.count("/"), len(p)))[0],
                         "docker/docker-compose.yml")

    def test_compose_files_in_big_repos_and_ranking(self):
        trees = {"HEAD": [{"path": "compose.yaml", "type": "blob"}, {"path": "docker", "type": "tree", "sha": "d1"},
                          {"path": "web", "type": "tree", "sha": "w1"}],
                 "d1": [{"path": "docker-compose.yml", "type": "blob"}]}
        real = net._tree
        net._tree = lambda o, r, sha, rec: (_ for _ in ()).throw(net.TooBig("big")) if rec and sha == "HEAD" else trees[sha]
        try:
            self.assertEqual(net.find_compose_files("o", "r", None), ["compose.yaml", "docker/docker-compose.yml"])
        finally:
            net._tree = real
        self.assertTrue(net.SIDE_RE.search(".devcontainer/docker-compose.yml"))
        self.assertFalse(net.SIDE_RE.search("docker/docker-compose.yml"))

    def test_published_image(self):
        real = registry.tag_exists
        registry.tag_exists = lambda image, tag: image == "owner/app"
        try:
            self.assertEqual(registry.published_image("Owner", "App"), "owner/app:latest")
            registry.tag_exists = lambda image, tag: None  # registry can't be checked
            self.assertIsNone(registry.published_image("o", "r"))
        finally:
            registry.tag_exists = real

    def test_parse_image(self):
        self.assertEqual(registry.parse_image("https://ghcr.io/ZachCurry13/SignalHop"), ("ghcr.io/zachcurry13/signalhop", "latest"))
        self.assertEqual(registry.parse_image("docker pull nginx:1.27"), ("nginx", "1.27"))
        self.assertEqual(registry.parse_image("host:5000/a/b:v2"), ("host:5000/a/b", "v2"))
        for bad in ("not a link", "a/b:bad tag", "a/../b", "-rf/x"):
            with self.assertRaises(net.NetError):
                registry.parse_image(bad)

    def test_compose_from_image(self):
        real, said = registry.image_config, []
        registry.image_config = lambda repo, tag: {"ExposedPorts": {"8989/tcp": {}, "7000-7010/udp": {}},
                                                   "Volumes": {"/config": {}}, "Env": ["PATH=/bin", "S6_X=1", "A=$x"]}
        real_say, source.ask.say = source.ask.say, lambda *a: said.extend(a)
        try:
            text = source.from_image("lscr.io/linuxserver/sonarr", "latest")
        finally:
            registry.image_config, source.ask.say = real, real_say
        s = compose.to_spec("sonarr", compose.load_services(compose.substitute(text, {}))["sonarr"])
        self.assertEqual((s["repository"], s["ports"], s["volumes"][0]["target"]), ("lscr.io/linuxserver/sonarr", [(None, 8989, "tcp")], "/config"))
        self.assertEqual(s["env"], {"PUID": "", "PGID": ""})  # s6 image: switches user itself
        self.assertTrue(any("7000-7010" in x for x in said))

    def test_local_build_name_swapped_for_published_image(self):
        real_exists, real_pub, real_say = registry.tag_exists, registry.published_image, source.ask.say
        registry.tag_exists = lambda repo, tag: None  # signalhop:local is in no registry
        registry.published_image = lambda o, r, tag="latest": f"ghcr.io/o/r:{tag}"
        source.ask.say = lambda *a: None
        try:
            svc = {"build": ".", "image": "signalhop:local"}
            source.use_published_image("app", svc, ("o", "r"))
            self.assertEqual(svc["image"], "ghcr.io/o/r:local")
            registry.tag_exists = lambda repo, tag: True  # a real published image stays
            svc = {"build": ".", "image": "ghcr.io/o/r:1"}
            source.use_published_image("app", svc, ("o", "r"))
            self.assertEqual(svc["image"], "ghcr.io/o/r:1")
        finally:
            registry.tag_exists, registry.published_image, source.ask.say = real_exists, real_pub, real_say

    def test_local_image_name_without_build(self):
        real = (registry.tag_exists, registry.published_image, source.ask.say)
        source.ask.say = lambda *a: None
        try:
            registry.tag_exists = lambda repo, tag: False  # nightowl:0.1.0 is on no registry
            registry.published_image = lambda o, r, tag="latest": f"ghcr.io/o/r:{tag}"
            svc = {"image": "nightowl:0.1.0"}
            source.use_published_image("nightowl", svc, ("o", "r"))
            self.assertEqual(svc["image"], "ghcr.io/o/r:0.1.0")  # the version asked for is kept
            registry.published_image = lambda o, r, tag="latest": None  # nothing published: say why, don't let TrueNAS fail
            with self.assertRaises(ComposeError) as e:
                source.use_published_image("nightowl", {"image": "nightowl:0.1.0"}, ("O", "Nightowl"))
            self.assertIn("push the tag", str(e.exception))
            registry.tag_exists = lambda repo, tag: None  # can't check (offline, private): leave it alone
            svc = {"image": "nightowl:0.1.0"}
            source.use_published_image("nightowl", svc, ("o", "r"))
            self.assertEqual(svc["image"], "nightowl:0.1.0")
            registry.tag_exists = lambda repo, tag: True  # a published image is never swapped
            svc = {"image": "ghcr.io/o/r:2"}
            source.use_published_image("app", svc, ("o", "r"))
            self.assertEqual(svc["image"], "ghcr.io/o/r:2")
        finally:
            registry.tag_exists, registry.published_image, source.ask.say = real
            ask._said.clear()

    def test_one_word_name_with_no_access_is_missing_but_owner_names_are_unknown(self):
        real = registry._call
        registry._call = lambda repo, what, accept, method="GET": (401, {}, b"")
        try:
            self.assertIs(registry.tag_exists("nightowl", "0.1.0"), False)   # official-image name: must be public
            self.assertIsNone(registry.tag_exists("someone/app", "1"))        # could be private: can't tell
        finally:
            registry._call = real

    def test_registry_host(self):
        self.assertEqual(registry._registry("nginx"), ("registry-1.docker.io", "library/nginx"))
        self.assertEqual(registry._registry("linuxserver/plex"), ("registry-1.docker.io", "linuxserver/plex"))
        self.assertEqual(registry._registry("ghcr.io/a/b"), ("ghcr.io", "a/b"))


class AskTests(unittest.TestCase):
    def setUp(self):
        from dockhand import ask
        self.ask = ask
        self.saved = ask.UI, ask.QUICK, ask.subprocess.run, ask.input if hasattr(ask, "input") else None
        self.calls = []

    def tearDown(self):
        a = self.ask
        a.UI, a.QUICK, a.subprocess.run = self.saved[:3]
        a.__dict__.pop("input", None)
        a._said.clear()

    def fake_whiptail(self, code, answer):
        def run(cmd, **kw):
            self.calls.append(cmd)
            return type("R", (), {"returncode": code, "stderr": answer})()
        self.ask.UI, self.ask.subprocess.run = True, run

    def test_quick_mode_skips_good_defaults_only(self):
        a = self.ask
        a.QUICK = True
        a.input = lambda prompt: "typed"
        self.assertEqual(a.ask("Port", "8080", lambda x: None), "8080")
        self.assertEqual(a.ask("Port", "80", lambda x: "busy" if x == "80" else None), "typed")
        self.assertEqual(a.ask("Value", ""), "typed")
        self.assertEqual(a.ask("Link", "x", always=True), "typed")
        self.assertEqual(a.choose("Pick", ["a", "b"], default="b"), "b")

    def test_whiptail_boxes(self):
        a = self.ask
        self.fake_whiptail(0, "2")
        a.say("  a note")
        self.assertEqual(a.choose("Pick", ["a", "b"]), "b")
        cmd = self.calls[-1]
        self.assertIn("--menu", cmd)
        self.assertTrue(cmd[cmd.index("--menu") + 1].startswith("  a note\nPick"))  # notes open the next box
        self.assertEqual(cmd[-4:], ["1", "a", "2", "b"])
        self.fake_whiptail(1, "")
        with self.assertRaises(KeyboardInterrupt):  # Cancel stops Dockhand
            a.ask("Name", "x")
        self.assertFalse(a.yes("Install it?"))  # yesno: exit 1 means No

    def test_value_starting_with_dash_uses_plain_prompt(self):
        a = self.ask
        self.fake_whiptail(0, "unused")
        a.input = lambda prompt: ""
        self.assertEqual(a.ask("Command", "--serve"), "--serve")
        real = a.shutil.get_terminal_size
        a.shutil.get_terminal_size = lambda fallback: (40, 30)  # narrow phone screen
        try:
            self.assertEqual(a.ask("Name", "x"), "x")
        finally:
            a.shutil.get_terminal_size = real
        self.assertEqual(self.calls, [])


class FolderTests(unittest.TestCase):
    SAVED = {"movies": "/mnt/tank/media/movies", "tv": "/mnt/tank/media/tv", "data": "/mnt/tank/media",
             "downloads": "/mnt/tank/downloads"}

    def test_shared_matching(self):
        self.assertEqual(folders.shared_for("/movies", self.SAVED), ("Movies", "/mnt/tank/media/movies"))
        self.assertEqual(folders.shared_for("/data/tvshows/", self.SAVED), ("TV", "/mnt/tank/media/tv"))
        self.assertIsNone(folders.shared_for("/app/movies", self.SAVED))  # not a top-level media folder
        self.assertIsNone(folders.shared_for("/music", self.SAVED))  # not set in setup
        self.assertIsNone(folders.shared_for("/data", self.SAVED))  # /data is never filled in silently
        self.assertTrue(folders.is_fast("/var/lib/postgresql/data") and folders.is_fast("/cache"))
        self.assertFalse(folders.is_fast("/config"))

    def test_storage_uses_shared_fast_and_asks_for_data(self):
        spec = {"volumes": [{"source": None, "target": t, "read_only": False}
                            for t in ("/config", "/movies", "/cache", "/data")]}
        asked = []
        real_ask, real_say, real_quick = ask.ask, ask.say, ask.QUICK
        ask.QUICK = True  # Default settings
        ask.say = lambda *a: None
        def fake(q, default="", check=None, always=False):
            if always:
                asked.append(q)
            return default if not always else "/mnt/tank/media"
        ask.ask = fake
        try:
            got = questions.pick_storage(spec, "/mnt/tank/appdata/app", self.SAVED, "/mnt/fast/apps/app")
        finally:
            ask.ask, ask.say, ask.QUICK = real_ask, real_say, real_quick
        self.assertEqual([s for s, _, _ in got], ["/mnt/tank/appdata/app/config", "/mnt/tank/media/movies",
                                                  "/mnt/fast/apps/app/cache", "/mnt/tank/media"])
        self.assertEqual(len(asked), 1)
        self.assertIn("/mnt/tank/media", asked[0])  # the question names your Data folder

    def test_settings_folders(self):
        base = {"storage": "datasets", "parent": "tank/appdata", "uid": 568, "gid": 568}
        self.assertIsNone(settings.check(base))  # older files have no folders
        self.assertIsNone(settings.check({**base, "folders": {**self.SAVED, "fast": "fast/apps", "newkind": "/mnt/x"}}))
        for bad in ({"movies": "/etc"}, {"movies": "/mnt/a/../etc"}, {"fast": "/mnt/fast"}, {"movies": 3}, []):
            self.assertIsNotNone(settings.check({**base, "folders": bad}), bad)

    def fake_mnt(self):
        root = tempfile.mkdtemp()
        for d in ("tank/media/Movies", "tank/films", "tank/.system/movies", "tank/a/b/c/movies", "tank/ix-apps/movies"):
            os.makedirs(os.path.join(root, d))
        return root

    def with_root(self, root, picks, call):
        real = (browse.ROOT, ask.choose)
        seen = []

        def choose(q, options, default=None, always=False):
            seen.append(options)
            want = next(picks)
            return next(o for o in options if o.startswith(want))
        browse.ROOT, ask.choose = root, choose
        try:
            return call(), seen
        finally:
            browse.ROOT, ask.choose = real

    def test_find_matches_nearby_folders_and_skips_truenas_ones(self):
        root = self.fake_mnt()
        found = browse.find(("movies", "films"), root)
        self.assertEqual(sorted(os.path.relpath(f, root) for f in found), ["tank/films", "tank/media/Movies"])

    def test_browse_walks_in_and_out(self):
        root = self.fake_mnt()
        got, seen = self.with_root(root, iter(["tank/", "media/", ".. ", "media/", "Use"]), browse.browse)
        self.assertEqual(got, os.path.join(root, "tank", "media"))
        self.assertIn("Movies/", seen[2])

    def test_access_tested_as_the_app_user(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return type("R", (), {"returncode": 0 if "-r" in cmd else 1})()
        real = (os.geteuid, access.shutil.which)
        os.geteuid, access.shutil.which = (lambda: 0), (lambda name: "/usr/bin/" + name)
        try:
            self.assertEqual(access.access("/mnt/tank/movies", 568, 568, run), "read only")
        finally:
            os.geteuid, access.shutil.which = real
        self.assertEqual(calls[0][:5], ["setpriv", "--reuid=568", "--regid=568", "--clear-groups", "test"])
        os.geteuid = lambda: 1000
        try:
            self.assertIsNone(access.access("/mnt/tank/movies", 568, 568, run))  # not root: can't test
        finally:
            os.geteuid = real[0]

    def test_create_new_shared_folder(self):
        root = self.fake_mnt()
        made = []
        real_ask, real_yes, real_check = ask.ask, ask.yes, truenas.check_host_path
        ask.ask, ask.yes = (lambda q, default="", check=None, always=False: default), (lambda q, d=False: True)
        truenas.check_host_path = lambda path: None  # the temporary tree isn't under /mnt
        try:
            got, _ = self.with_root(root, iter([browse.CREATE, "tank/", "Use"]), lambda: browse.pick_folder(
                "Podcasts", ("podcasts",), create=lambda p: (made.append(p), os.makedirs(p)), near=root))
        finally:
            ask.ask, ask.yes, truenas.check_host_path = real_ask, real_yes, real_check
        self.assertEqual(got, os.path.join(root, "tank", "podcasts"))
        self.assertEqual(made, [got])

    def test_acl_entry_added_and_everything_else_kept(self):
        base = [{"tag": t, "perms": {"READ": True, "WRITE": w, "EXECUTE": True}, "default": d, "id": -1, "who": None}
                for d in (False, True) for t, w in (("USER_OBJ", True), ("GROUP_OBJ", False), ("OTHER", False))]
        new = access.with_user(base, 568)
        self.assertEqual(new[:6], base)  # untouched, in order
        added = {(e["tag"], e["default"]): e for e in new[6:]}
        self.assertEqual(set(added), {("USER", False), ("MASK", False), ("USER", True), ("MASK", True)})
        self.assertEqual(added[("USER", False)]["id"], 568)
        self.assertTrue(all(e["perms"] == access.RWX for e in added.values()))
        plain = access.with_user(base[:3], 568)  # no default entries: none are invented
        self.assertFalse(any(e["default"] for e in plain))

    def test_grant_refuses_nfsv4_and_sends_posix(self):
        sent = []

        def midclt(method, *p, **kw):
            sent.append((method, p))
            return {"acltype": kind, "acl": []} if method == "filesystem.getacl" else None
        real, truenas.midclt = truenas.midclt, midclt
        try:
            kind = "NFS4"
            self.assertIn("Edit Permissions", access.grant("/mnt/tank/m", 568))
            kind = "POSIX1E"
            self.assertIsNone(access.grant("/mnt/tank/m", 568))
        finally:
            truenas.midclt = real
        method, (body,) = sent[-1]
        self.assertEqual((method, body["acltype"], body["options"]), ("filesystem.setacl", "POSIX1E", {"recursive": False}))

    def test_new_app_ports_come_from_the_range(self):
        real = ask.ask
        ask.ask = lambda q, default="", check=None, always=False: default
        try:
            got = questions.pick_ports({"ports": [(8080, 8080, "tcp"), (None, 9000, "tcp")]}, {31000},
                                       lambda port, proto: port == 31001, start=31000)
            kept = questions.pick_ports({"ports": [(8080, 8080, "tcp")]}, set())
        finally:
            ask.ask = real
        self.assertEqual(got, [(31002, 8080, "tcp"), (31003, 9000, "tcp")])
        self.assertEqual(kept, [(8080, 8080, "tcp")])  # edit keeps the current port as its default

    def test_setup_menu(self):
        root = self.fake_mnt()
        movies = os.path.join(root, "tank", "media", "Movies")
        got, seen = self.with_root(root, iter(["Movies: not set", movies, "Done"]),
                                   lambda: folders.pick_folders(True, {"tv": "/mnt/tank/tv"}, lambda q, s: ""))
        self.assertEqual(got, {"tv": "/mnt/tank/tv", "movies": movies})
        self.assertEqual(seen[1][-3:], [browse.BROWSE, browse.TYPE, browse.CLEAR])


class ServiceMenuTests(unittest.TestCase):
    def test_roles_default_and_companion_note(self):
        services = compose.load_services("""
services:
  db: {image: postgres:16}
  app: {image: ghcr.io/acme/family:1, depends_on: [db]}
  watchtower: {image: containrrr/watchtower, depends_on: [app]}
""")
        question, labels, default = compose.service_menu(services)
        self.assertEqual(list(labels), ["db  (database)", "app  (the app)",
                                        "watchtower  (auto-updater, not needed on TrueNAS)"])
        self.assertEqual(default, "app  (the app)")
        self.assertIn("runs as 3 containers", question)
        self.assertIn("(app needs db), each as its own Custom App", question)  # the auto-updater isn't needed


class CompanionTests(unittest.TestCase):
    SERVICES = """
services:
  db: {image: postgres:16, environment: {POSTGRES_PASSWORD: pw}, volumes: ["./pg:/var/lib/postgresql/data"],
       ports: ["5432:5432"]}
  cache: {image: redis:7}
  worker: {image: acme/worker, depends_on: [cache]}
  app: {image: acme/app, depends_on: [db, worker]}
  watchtower: {image: containrrr/watchtower, depends_on: [app]}
"""

    def test_find_follows_needs_and_skips_auto_updaters(self):
        services = compose.load_services(self.SERVICES)
        self.assertEqual(companions.find(services, "app"), ["db", "cache", "worker"])  # cache before its worker

    def test_network_made_once_and_names_checked(self):
        calls, exists = [], {"dockhand-fam": 1}

        def run(cmd, **kw):
            calls.append(cmd[:3])
            return type("R", (), {"returncode": exists.pop(cmd[-1], 0) if cmd[2] == "inspect" else 0, "stderr": ""})()
        self.assertTrue(companions.ensure_network("dockhand-fam", run))   # inspect fails: created
        self.assertFalse(companions.ensure_network("dockhand-fam", run))  # now it exists
        self.assertEqual(calls, [["docker", "network", "inspect"], ["docker", "network", "create"],
                                 ["docker", "network", "inspect"]])
        with self.assertRaises(truenas.TrueNASError):
            companions.ensure_network("dockhand-x; rm -rf /", run)

    def test_plan_gives_each_companion_the_network_and_no_ports(self):
        services = compose.load_services(self.SERVICES)
        real = ask.ask
        ask.ask = lambda q, default="", check=None, always=False: default
        try:
            out = companions.plan("fam", services, ["db"], {"folders": {}}, ("/mnt/tank/apps/fam", "/mnt/fast/fam"),
                                  "UTC", 568, 568, {"pw"})  # the password was given once already
        finally:
            ask.ask = real
            ask._said.clear()
        name, spec, values, storage, dirs = out[0]
        self.assertEqual((name, values["ports"]), ("fam-db", []))
        self.assertEqual(values["networks"], [{"name": "dockhand-fam", "config": {"aliases": ["db"]}}])
        self.assertEqual(storage[0][0], "/mnt/fast/fam-db/data")  # the database goes to fast storage
        self.assertEqual(set(values["networks"][0]), {"name", "config"})


class ProgressTests(unittest.TestCase):
    def test_job_progress_shown_and_result_kept(self):
        import io
        from dockhand import progress
        script = ("import sys,time\nfor i in (10, 50, 100):\n    sys.stdout.write(f'Status: pulling {i}%\\r'); "
                  "sys.stdout.flush()\nprint()\nprint('{\"ok\": 1}')")
        out = io.StringIO()
        r = progress.run_job([sys.executable, "-c", script], 30, out)
        self.assertEqual((r.returncode, json.loads(r.stdout.strip().splitlines()[-1])), (0, {"ok": 1}))
        self.assertIn("Status: pulling 50%", out.getvalue())
        self.assertNotIn('"ok"', out.getvalue())  # the result line isn't shown as progress

    def test_quiet_job_shows_the_wait(self):
        import io
        from dockhand import progress
        script = "import time; print('Status: pulling', flush=True); time.sleep(1.2); print('{}')"
        out = io.StringIO()
        progress.run_job([sys.executable, "-c", script], 30, out, tick=0.4)
        self.assertIn("Status: pulling (0 min 0 s; TrueNAS is still on it)", out.getvalue())

    def test_job_timeout(self):
        import io
        from dockhand import progress
        with self.assertRaises(subprocess.TimeoutExpired):
            progress.run_job([sys.executable, "-c", "import time; time.sleep(5)"], 0.3, io.StringIO())


class DockerPullTests(unittest.TestCase):
    @staticmethod
    def fake(lines, status=200):
        class Conn:
            def __init__(self, path):
                self.asked = None

            def request(self, method, url):
                Conn.url = url

            def getresponse(self):
                r = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in lines))
                r.status = status
                return r
        return Conn

    def test_bar_counts_bytes_and_never_goes_back(self):
        from dockhand import dockerpull
        msgs = [{"id": "a", "status": "Downloading", "progressDetail": {"current": 50, "total": 100}},
                {"id": "b", "status": "Downloading", "progressDetail": {"current": 0, "total": 300}},
                {"id": "a", "status": "Download complete"},
                {"id": "b", "status": "Downloading", "progressDetail": {"current": 300, "total": 300}},
                {"status": "Status: Downloaded newer image for acme/app:1"}]
        out = io.StringIO()
        conn = self.fake(msgs)
        self.assertTrue(dockerpull.pull("ghcr.io/acme/app", "1", out, conn))
        self.assertIn("fromImage=ghcr.io%2Facme%2Fapp&tag=1", conn.url)
        text = out.getvalue()
        self.assertIn(" 50%", text)     # 50 of 100 bytes
        self.assertNotIn(" 12%", text)  # the second layer appearing doesn't pull the bar back
        self.assertIn("100%", text)

    def test_errors_hand_over_to_truenas(self):
        from dockhand import dockerpull
        out = io.StringIO()
        self.assertFalse(dockerpull.pull("ghcr.io/acme/private", "1", out, self.fake([{"error": "denied"}])))
        self.assertFalse(dockerpull.pull("acme/app", "1", out, self.fake([], status=500)))
        self.assertFalse(dockerpull.pull("acme/app; rm -rf /", "1", out, self.fake([])))

        def broken(path):
            raise FileNotFoundError(path)
        self.assertFalse(dockerpull.pull("acme/app", "1", out, broken))


class NightlyTests(unittest.TestCase):
    def fake(self, calls, configs, states=None, snaps=()):
        def midclt(method, *p, **kw):
            calls.append((method,) + p)
            if method == "app.config":
                return configs[p[0]]
            if method == "app.query":
                return [{"name": p[0][0][2], "state": (states or {}).get(p[0][0][2], "RUNNING")}]
            if method == "pool.snapshot.query":
                return list(snaps)
            if method == "cronjob.query":
                return []
            return None
        return midclt

    def setUp(self):
        from dockhand import nightly
        self.nightly = nightly
        self.real = (truenas.midclt, truenas.dataset_exists, nightly.RESULT, time.sleep if hasattr(time, "sleep") else None)
        self.tmp = tempfile.mkdtemp()
        nightly.RESULT = os.path.join(self.tmp, "nightly.json")
        truenas.dataset_exists = lambda ds: True

    def tearDown(self):
        truenas.midclt, truenas.dataset_exists, self.nightly.RESULT = self.real[:3]
        ask._said.clear()

    def test_updates_only_floating_tags_with_a_newer_image(self):
        calls = []
        cfg = {n: {"image": {"tag": t}, "storage": []} for n, t in (("a", "latest"), ("b", "2.1"), ("c", "latest"),
                                                                     ("d", "latest"))}
        truenas.midclt = self.fake(calls, cfg, states={"c": "STOPPED"})
        real_wait = truenas.wait_running
        truenas.wait_running = lambda name: truenas.app_state(name)
        apps_ = [{"name": "a", "custom": True, "image_update": True, "state": "RUNNING"},
                 {"name": "b", "custom": True, "image_update": True, "state": "RUNNING"},   # pinned: never overnight
                 {"name": "c", "custom": True, "image_update": True, "state": "RUNNING"},
                 {"name": "d", "custom": True, "image_update": True, "state": "STOPPED"},   # stopped: left alone
                 {"name": "plex", "custom": False, "image_update": True, "state": "RUNNING"}]
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                done = self.nightly.run(apps_)
        finally:
            truenas.wait_running = real_wait
        pulled = [c[1] for c in calls if c[0] == "app.pull_images"]
        self.assertEqual((pulled, done["updated"], done["failed"]), (["a", "c"], ["a"], ["c"]))
        self.assertIn("dockhand logs c", err.getvalue())
        self.assertIn("NOT running after the update: c", self.nightly.last())
        self.assertIn("not running, so left alone: d", self.nightly.last())

    def test_prune_keeps_the_newest_seven_and_only_its_own(self):
        names = [f"dockhand-202612{d:02d}-030000" for d in range(1, 11)] + ["auto-2026-12-01", "manual"]
        snaps = [{"id": f"tank/apps/x@{n}", "dataset": "tank/apps/x", "snapshot_name": n} for n in names]
        snaps.append({"id": "tank/apps/xy@dockhand-20261201-030000", "dataset": "tank/apps/xy",
                      "snapshot_name": "dockhand-20261201-030000"})  # another dataset that merely starts alike
        calls = []
        truenas.midclt = self.fake(calls, {}, snaps=snaps)
        self.assertEqual(self.nightly.prune("tank/apps/x"), 3)
        gone = [c[1] for c in calls if c[0] == "pool.snapshot.delete"]
        self.assertEqual(gone, [f"tank/apps/x@dockhand-202612{d:02d}-030000" for d in (1, 2, 3)])

    def test_schedule_adds_a_3am_job_with_the_known_fields(self):
        calls = []
        truenas.midclt = self.fake(calls, {})
        real = updater.own_file
        updater.own_file = lambda: "/root/dockhand.pyz"
        try:
            self.nightly.schedule(True)
        finally:
            updater.own_file = real
        body = next(c[1] for c in calls if c[0] == "cronjob.create")
        self.assertEqual(set(body), {"enabled", "description", "user", "command", "schedule", "stdout", "stderr"})
        self.assertEqual((body["command"], body["schedule"]["hour"]), ("python3 /root/dockhand.pyz nightly", "3"))


class ManageTests(unittest.TestCase):
    def test_companion_found_by_its_shared_network(self):
        joined = {"networks": [{"name": "dockhand-fam", "config": {"aliases": ["db"]}}]}
        self.assertEqual(companions.part_of("fam-db", joined), "fam")
        self.assertIsNone(companions.part_of("fam", joined))  # the app itself joins its own network
        self.assertIsNone(companions.part_of("other", joined))

    def test_lifecycle_errors_are_this_apps_and_cut_short(self):
        from dockhand import manage
        path = os.path.join(tempfile.mkdtemp(), "log")
        with open(path, "w") as f:
            f.write("[2026/12/10 09:48:15] (ERROR) Failed 'up' action for 'fam' app: " + "x" * 5000 + " 503 Unavailable\n")
            f.write("[2026/12/10 09:50:00] (ERROR) Failed 'up' action for 'fam-db' app: other\n")
        errors = manage.lifecycle_errors("fam", path)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].endswith("503 Unavailable") and len(errors[0]) < 500)

    def test_old_log_entries_say_how_old_they_are(self):
        from dockhand import manage
        now = time.mktime(time.strptime("2026/12/20 22:00:00", "%Y/%m/%d %H:%M:%S"))
        self.assertTrue(manage.aged("[2026/09/24 10:36:46] (ERROR) x", now).startswith("(87 days ago"))
        self.assertTrue(manage.aged("[2026/12/20 15:00:00] x", now).startswith("(7 hours ago)"))
        self.assertEqual(manage.aged("[2026/12/20 21:50:00] x", now), "[2026/12/20 21:50:00] x")
        self.assertEqual(manage.aged("no date here", now), "no date here")


class ControlTests(unittest.TestCase):
    def run_control(self, action, jobs=(), answer=True):
        from dockhand import control
        calls, pending = [], list(jobs)

        def midclt(method, *params, **kw):
            if method == "core.get_jobs":
                return list(pending)
            calls.append((method,) + params)
            if method == "core.job_abort":
                pending.clear()

        real = (truenas.midclt, truenas.wait_running, control.installed, control.helpers_of, ask.yes)
        truenas.midclt, truenas.wait_running = midclt, lambda n: "RUNNING"
        control.installed = lambda: [{"name": "fam", "custom": True, "state": "STOPPED"}]
        control.helpers_of = lambda name, apps: ["fam-db"]
        ask.yes = lambda q, default: answer
        try:
            control.run(action, "fam")
        finally:
            truenas.midclt, truenas.wait_running, control.installed, control.helpers_of, ask.yes = real
        return calls

    def test_restart_stops_the_app_first_and_starts_companions_first(self):
        self.assertEqual(self.run_control("restart"), [("app.stop", "fam"), ("app.stop", "fam-db"),
                                                       ("app.start", "fam-db"), ("app.start", "fam")])

    def test_stuck_job_is_canceled_only_on_yes(self):
        job = {"id": 7, "method": "app.start", "progress": {"percent": 20, "description": "Starting 'fam' app"}}
        self.assertEqual(self.run_control("start", [job])[0], ("core.job_abort", 7))
        self.assertEqual(self.run_control("start", [job], answer=False), [])


class PickTagTests(unittest.TestCase):
    def pick(self, versions):
        real = (net.latest_release, registry.tag_exists, ask.ask)
        net.latest_release = lambda owner, repo: "v1.4.0"
        registry.tag_exists = lambda repo, tag: tag == "1.4.0"
        ask.ask = lambda q, default="", check=None, always=False: default
        try:
            return questions.pick_tag({"tag": "latest", "repository": "ghcr.io/o/app"}, ("o", "app"), versions)
        finally:
            net.latest_release, registry.tag_exists, ask.ask = real
            ask._said.clear()

    def test_pin_turns_latest_into_the_release_and_follow_keeps_latest(self):
        self.assertEqual((self.pick("pin"), self.pick("latest")), ("1.4.0", "latest"))

    def test_settings_accept_only_pin_or_latest(self):
        good = {"storage": "ixvolume", "uid": 568, "gid": 568}
        self.assertIsNone(settings.check({**good, "versions": "latest"}))
        self.assertIn("versions", settings.check({**good, "versions": "newest"}) or "")


class SettingsFormatTests(unittest.TestCase):
    def test_saved_with_format_and_newer_format_refused(self):
        path = os.path.join(tempfile.mkdtemp(), "settings.json")
        good = {"storage": "ixvolume", "uid": 568, "gid": 568}
        settings.save(good, path)
        self.assertEqual(settings.load(path)["format"], settings.FORMAT)
        with open(path, "w") as f:
            json.dump(good, f)  # written by a copy from before formats: still read
        self.assertEqual(settings.load(path)["uid"], 568)
        with open(path, "w") as f:
            json.dump({**good, "format": settings.FORMAT + 1}, f)
        with self.assertRaises(settings.SettingsError) as e:
            settings.load(path)
        self.assertIn("newer Dockhand", str(e.exception))
        with open(path) as f:
            self.assertEqual(json.load(f)["format"], settings.FORMAT + 1)  # left as it was


class TrueNASVersionTests(unittest.TestCase):
    def test_warns_only_off_the_checked_versions(self):
        from dockhand import startup
        self.assertIsNone(startup.truenas_warning(lambda m: "TrueNAS-25.10.0.1"))
        self.assertIn("26.04", startup.truenas_warning(lambda m: "TrueNAS-26.04.0") or "")
        self.assertIsNone(startup.truenas_warning(lambda m: None))  # can't tell: say nothing


class ListRowTests(unittest.TestCase):
    def test_rows_are_short_with_state_only_when_not_running(self):
        cfgs = {"fam": {"image": {"tag": "latest"}, "ports": [{"port_number": 31000}], "networks": [{"name": "dockhand-fam"}]},
                "fam-db": {"image": {"tag": "18"}, "networks": [{"name": "dockhand-fam"}]}}
        real = truenas.midclt
        truenas.midclt = lambda m, name: cfgs[name]
        try:
            rows = apps.rows_for([{"name": "fam", "custom": True, "state": "STOPPED"},
                                  {"name": "fam-db", "custom": True, "state": "RUNNING"},
                                  {"name": "plex", "custom": False, "state": "RUNNING"}])
        finally:
            truenas.midclt = real
        self.assertEqual(rows, ["fam       ix-app :latest  :31000 stopped",
                                "└ fam-db  ix-app :18      for fam",
                                "plex      catalog"])


class RemoveTests(unittest.TestCase):
    def test_remove_takes_companions_keeps_folders_and_asks_first(self):
        from dockhand import manage
        query = [{"name": n, "metadata": {"name": "ix-app"}, "state": "RUNNING"} for n in ("fam", "fam-db", "famous")]
        cfgs = {"fam": {"storage": [{"type": "host_path", "host_path_config": {"path": "/mnt/tank/apps/fam"}}],
                        "networks": [{"name": "dockhand-fam"}]},
                "fam-db": {"storage": [], "networks": [{"name": "dockhand-fam"}]},
                "famous": {"storage": []}}
        calls, ran, asked = [], [], []
        real = (truenas.midclt, ask.yes, manage.subprocess.run)
        truenas.midclt = lambda m, *p, **kw: calls.append((m,) + p) or (query if m == "app.query" else cfgs.get(p[0]))
        manage.subprocess.run = lambda cmd, **kw: ran.append(cmd)
        try:
            ask.yes = lambda q, default=True: asked.append(q) or False
            with contextlib.redirect_stdout(io.StringIO()):
                manage.remove("fam")
            self.assertFalse([c for c in calls if c[0] == "app.delete"])  # answered no: nothing removed
            ask.yes = lambda q, default=True: True
            with contextlib.redirect_stdout(io.StringIO()):
                manage.remove("fam")
        finally:
            truenas.midclt, ask.yes, manage.subprocess.run = real
            ask._said.clear()
        self.assertIn("Remove fam and fam-db? Their folders stay, with the data: /mnt/tank/apps/fam.", asked[0])
        self.assertEqual([c[1] for c in calls if c[0] == "app.delete"], ["fam", "fam-db"])
        self.assertEqual(ran, [["docker", "network", "rm", "dockhand-fam"]])


class CompanionResumeTests(unittest.TestCase):
    def test_installed_companion_is_kept_with_its_password(self):
        real = (truenas.app_exists, truenas.midclt)
        truenas.app_exists = lambda name: name == "fam-db"
        truenas.midclt = lambda method, *a: {"envs": [{"name": "POSTGRES_PASSWORD", "value": "first"}]}
        try:
            kept = companions.installed_envs("fam", ["db", "cache"])
        finally:
            truenas.app_exists, truenas.midclt = real
        self.assertEqual(kept, {"fam-db": {"POSTGRES_PASSWORD": "first"}})
        services = compose.load_services(CompanionTests.SERVICES)
        out = companions.plan("fam", services, ["db"], {"folders": {}}, (None, None), "UTC", 568, 568, skip=kept)
        self.assertEqual(out, [])  # nothing to install again


class HostValueTests(unittest.TestCase):
    def test_nas_mac_from_default_route(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "route"), "w") as f:
            f.write("Iface\tDestination\tGateway\nbr1\t0001A8C0\t00000000\neno1\t00000000\t0101A8C0\n")
        os.makedirs(os.path.join(d, "eno1"))
        with open(os.path.join(d, "eno1", "address"), "w") as f:
            f.write("aa:bb:cc:dd:ee:ff\n")
        self.assertEqual(truenas.nas_mac(os.path.join(d, "route"), d), "aa:bb:cc:dd:ee:ff")
        self.assertIsNone(truenas.nas_mac(os.path.join(d, "missing"), d))

    def test_env_fills_host_facts_and_keeps_optional_empty(self):
        real = (truenas.nas_mac, truenas.nas_address, ask.QUICK)
        truenas.nas_mac, truenas.nas_address, ask.QUICK = (lambda: "aa:bb:cc:dd:ee:ff"), (lambda: "192.0.2.7"), True
        try:
            env = questions.pick_env({"env": {"FAMILYFI_HOST_MAC": "", "HOST_IP": "", "TRUSTED_PROXIES": "",
                                              "SET_HOST_MAC": "11:22:33:44:55:66"}}, "UTC", 568, 568, set())
        finally:
            truenas.nas_mac, truenas.nas_address, ask.QUICK = real
            ask._said.clear()
        self.assertEqual(env, {"FAMILYFI_HOST_MAC": "aa:bb:cc:dd:ee:ff", "HOST_IP": "192.0.2.7",
                               "TRUSTED_PROXIES": "", "SET_HOST_MAC": "11:22:33:44:55:66"})


class UpdaterTests(unittest.TestCase):
    def test_versions_and_sums(self):
        self.assertTrue(updater.parse("v0.10.0") > updater.parse("0.9.9"))
        self.assertIsNone(updater.parse("latest"))
        good = "a" * 64
        self.assertEqual(updater.expected_sum(f"{good}  dockhand.pyz\n"), good)
        self.assertIsNone(updater.expected_sum(f"{good}  other.pyz\nnot-a-hash  dockhand.pyz"))

    def run_update(self, body, sums_for, started="dockhand 9.9.9"):
        import hashlib
        d = tempfile.mkdtemp()
        path = os.path.join(d, "dockhand.pyz")
        with open(path, "wb") as f:
            f.write(b"old copy")
        files = {"SHA256SUMS": f"{hashlib.sha256(sums_for).hexdigest()}  dockhand.pyz".encode(), "dockhand.pyz": body}
        real = (updater.own_file, updater.net.get, updater.subprocess.run)
        updater.own_file = lambda: path
        updater.net.get = lambda url, accept=None: files[url.rsplit("/", 1)[-1]]
        updater.subprocess.run = lambda *a, **k: type("R", (), {"stdout": started + "\n"})()
        said = []
        try:
            tag = updater.update(said.append, restart=False, tag="v9.9.9")
        finally:
            updater.own_file, updater.net.get, updater.subprocess.run = real
        with open(path, "rb") as f:
            now = f.read()
        return tag, now, sorted(os.listdir(d)), said

    def test_update_swaps_in_checked_copy_and_keeps_old(self):
        tag, now, files, _ = self.run_update(b"new copy", b"new copy")
        self.assertEqual((tag, now, files), ("v9.9.9", b"new copy", ["dockhand.pyz", "dockhand.pyz.old"]))

    def test_bad_checksum_or_broken_copy_changes_nothing(self):
        for body, sums_for, started in ((b"tampered", b"new copy", "dockhand 9.9.9"), (b"new", b"new", "Traceback")):
            tag, now, files, said = self.run_update(body, sums_for, started)
            self.assertEqual((tag, now, files), (None, b"old copy", ["dockhand.pyz"]))
            self.assertIn("carrying on", said[0])


class ResourceTests(unittest.TestCase):
    def test_ram_folders_gpu_and_limits(self):
        text = """
services:
  web:
    image: acme/web:1
    devices: ["/dev/dri:/dev/dri", "/dev/ttyUSB0"]
    tmpfs: ["/tmp/hls:size=256M", "/run"]
    volumes: [{type: tmpfs, target: /cache, tmpfs: {size: 1073741824}}]
"""
        spec = compose.to_spec("web", compose.load_services(text)["web"])
        self.assertEqual(spec["tmpfs"], [("/tmp/hls", 256), ("/run", 500), ("/cache", 1024)])
        self.assertTrue(spec["gpu"])
        self.assertEqual(spec["skipped"], ["device /dev/ttyUSB0"])
        v = truenas.build_values(spec, tz="UTC", uid=568, gid=568, ports=[], storage=[], env={},
                                 limits={"cpus": 4, "memory": 8192}, gpu=True)
        res = v["resources"]
        self.assertEqual((set(res), set(res["limits"]), set(res["gpus"])),
                         (FORM_RESOURCES_KEYS, FORM_LIMITS_KEYS, FORM_GPUS_KEYS))
        self.assertTrue(res["enable_resource_limits"] and res["gpus"]["use_all_gpus"])
        self.assertEqual(set(v["storage"][0]["tmpfs_config"]), FORM_TMPFS_KEYS)
        plain = truenas.build_values(spec, tz="UTC", uid=1, gid=1, ports=[], storage=[], env={})["resources"]
        self.assertEqual((plain["enable_resource_limits"], "limits" in plain), (False, False))

    def test_limits_setting_checked(self):
        base = {"storage": "ixvolume", "uid": 568, "gid": 568}
        self.assertIsNone(settings.check({**base, "limits": None}))
        self.assertIsNone(settings.check({**base, "limits": {"cpus": 2, "memory": 4096}}))
        for bad in ({"cpus": 0, "memory": 1}, {"cpus": "2", "memory": 1}, {"cpus": True, "memory": 1}, 5):
            self.assertIsNotNone(settings.check({**base, "limits": bad}))


class AppsTests(unittest.TestCase):
    QUERY = [{"name": "plex", "state": "RUNNING", "metadata": {"name": "plex"}, "human_version": "1.3.30"},
             {"name": "kuma", "state": "RUNNING", "metadata": {"name": "ix-app"}, "human_version": "1.4.11"}]

    def config(self):
        return {"image": {"repository": "louislam/uptime-kuma", "tag": "1.23.0", "pull_policy": "missing"},
                "ports": [{"port_number": 3001, "container_port": 3001, "protocol": "tcp"}],
                "envs": [{"name": "API_KEY", "value": "s3cret"}], "storage": [{"type": "host_path"}],
                "resources": {"enable_resource_limits": False,
                              "gpus": {"use_all_gpus": False, "kfd_device_exists": False, "nvidia_gpu_selection": {}}}}

    def run_edit(self, choices, answers, yeses, pick="kuma"):
        sent, cfg = [], self.config()

        def midclt(method, *params, **kw):
            sent.append((method, params))
            return {"app.query": self.QUERY, "app.config": cfg}.get(method)
        real = (truenas.midclt, truenas.used_ports, truenas.port_busy, registry.tag_pages, registry.tag_exists,
                ask.choose, ask.ask, ask.yes, truenas.wait_running)
        truenas.midclt, truenas.used_ports, truenas.port_busy = midclt, lambda: {3001, 8080}, lambda p, proto: False
        registry.tag_pages = lambda r, pages=1: (["1.22.0", "1.23.4", "2.0.0-beta", "latest"], False)
        registry.tag_exists = lambda r, t: True
        choices, answers, yeses = iter(choices), iter(answers), iter(yeses)
        def choose(q, options, default=None, always=False):
            want = next(choices)
            return next(o for o in options if o.startswith(want))

        def answer(q, default="", check=None, always=False):
            a = next(answers) or default
            if check and check(a):
                raise ValueError(check(a))  # a real prompt would ask again
            return a
        ask.choose, ask.ask = choose, answer
        ask.yes = lambda q, default=False: next(yeses)
        truenas.wait_running = lambda name, **kw: "RUNNING"  # the real one waits for the app to settle
        try:
            changes = apps.edit(pick)
        finally:
            (truenas.midclt, truenas.used_ports, truenas.port_busy, registry.tag_pages, registry.tag_exists,
             ask.choose, ask.ask, ask.yes, truenas.wait_running) = real
        ask.flush()
        return changes, sent, cfg

    def test_numbers_follow_names_and_catalog_apps_are_refused(self):
        rows = sorted([{"name": "plex", "custom": False}, {"name": "kuma", "custom": True}], key=lambda a: a["name"])
        self.assertEqual(apps.find("1", rows)["name"], "kuma")
        self.assertIsNone(apps.find("3", rows))
        with self.assertRaises(truenas.TrueNASError):
            self.run_edit([], [], [], pick="plex")

    def test_edit_sends_whole_config_with_only_the_changes(self):
        choices = ["Version", "Ports", "CPU and RAM", "GPU", "Save"]
        answers = ["", "8081", "4", "8192"]  # Enter takes the suggested 1.23.4; port 8081; 4 CPUs, 8192 MB
        changes, sent, cfg = self.run_edit(choices, answers, [True, True, True])
        self.assertEqual(len(changes), 4)
        method, (name, body) = next(s for s in sent if s[0] == "app.update")
        self.assertEqual((method, name), ("app.update", "kuma"))
        values = body["values"]
        self.assertEqual(values["image"]["tag"], "1.23.4")
        self.assertEqual(values["ports"][0]["port_number"], 8081)
        self.assertEqual(values["resources"]["limits"], {"cpus": 4, "memory": 8192})
        self.assertTrue(values["resources"]["enable_resource_limits"] and values["resources"]["gpus"]["use_all_gpus"])
        self.assertEqual((values["envs"], values["storage"]), (self.config()["envs"], self.config()["storage"]))

    def test_app_that_wont_run_is_restarted_then_put_back(self):
        states, sent, slept = iter(["STOPPED"] * 40 + ["RUNNING"] * 40), [], []

        def midclt(method, *params, **kw):
            sent.append((method, params))
            return [{"name": "kuma", "state": next(states)}] if method == "app.query" else None
        real = truenas.midclt
        truenas.midclt = midclt
        try:
            self.assertEqual(truenas.update_app("kuma", {"image": "new"}, sleep=slept.append), "STOPPED")
            self.assertEqual(truenas.update_app("kuma", {"image": "old"}, sleep=slept.append), "RUNNING")
        finally:
            truenas.midclt = real
        methods = [m for m, _ in sent if m != "app.query"]
        self.assertEqual(methods, ["app.update", "app.stop", "app.start", "app.update"])
        self.assertEqual(sent[-1][0], "app.query")

    def test_used_port_refused_and_leaving_sends_nothing(self):
        with self.assertRaisesRegex(ValueError, "another app"):
            self.run_edit(["Ports"], ["8080"], [])
        changes, sent, _ = self.run_edit(["Leave"], [], [])
        self.assertIsNone(changes)
        self.assertNotIn("app.update", [m for m, _ in sent])

    def test_list_menu_sends_catalog_apps_back_and_opens_custom_ones(self):
        cfg = self.config()
        real = (truenas.midclt, ask.choose, apps.edit, apps.sys.stdin, truenas.nas_address)
        truenas.midclt = lambda method, *p, **kw: {"app.query": self.QUERY, "app.config": cfg}.get(method)
        truenas.nas_address = lambda: "192.0.2.7"
        picks, shown, opened = iter(["plex", "kuma"]), [], []

        questions_seen = []

        def choose(q, options, default=None, always=False):
            shown.append(options)
            questions_seen.append(q)
            want = next(picks)
            return next(o for o in options if o.startswith(want))
        ask.choose, apps.edit = choose, lambda name, dry, rows: opened.append(name)
        apps.sys.stdin = type("TTY", (), {"isatty": lambda self: True})()
        try:
            apps.listing(note="Nightly updates (2026-12-14 03:02): nothing needed")
        finally:
            truenas.midclt, ask.choose, apps.edit, apps.sys.stdin, truenas.nas_address = real
            ask._said.clear()
        self.assertEqual(shown[0], ["kuma  ix-app :1.23.0  :3001", "plex  catalog", "Leave"])
        self.assertTrue(questions_seen[0].startswith("Nightly updates (2026-12-14 03:02)"))  # inside the box
        self.assertEqual((len(shown), opened), (2, ["kuma"]))

    def test_check_uses_truenas_flag_for_latest_and_tags_for_versions(self):
        query = [{"name": "a", "metadata": {"name": "ix-app"}, "image_updates_available": True},
                 {"name": "b", "metadata": {"name": "ix-app"}, "image_updates_available": False},
                 {"name": "c", "metadata": {"name": "ix-app"}},
                 {"name": "plex", "metadata": {"name": "plex"}, "image_updates_available": True,
                  "upgrade_available": True, "human_version": "1.4_1.3.30", "latest_version": "1.3.31"},
                 {"name": "immich", "metadata": {"name": "immich"}, "upgrade_available": False}]
        tags = {"a": "latest", "b": "latest", "c": "1.2.0"}
        real = (truenas.midclt, registry.tag_pages, net.releases)
        truenas.midclt = lambda m, *p, **kw: (query if m == "app.query" else
                                               {"image": {"repository": "ghcr.io/o/r", "tag": tags[p[0]]}})
        registry.tag_pages = lambda r, pages=1: (["1.2.0", "1.3.0"], False)
        net.releases = lambda owner, repo: [("v1.4.0", "2026-12-09", "Not yet tagged"),
                                            ("v1.3.0", "2026-12-01", "Faster search"), ("v1.2.0", "2026-11-01", "Old")]
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                versions.check()
        finally:
            truenas.midclt, registry.tag_pages, net.releases = real
        text = out.getvalue()
        self.assertIn("a: TrueNAS says a newer 'latest'", text)
        self.assertIn("b: 'latest' is up to date", text)
        self.assertIn("c: ghcr.io/o/r 1.2.0 -> 1.3.0\n    v1.3.0 (2026-12-01) Faster search\n    more:", text)
        self.assertIn("a: TrueNAS says a newer 'latest' image is out\n    v1.4.0", text)  # latest: newest few
        self.assertIn("plex (catalog): 1.4_1.3.30 -> 1.3.31", text)
        self.assertIn("2 Custom App(s) and 1 catalog app(s) have a newer version; 1 catalog app(s) are up to date", text)

    def test_after_install_shows_state_and_real_address(self):
        real = (truenas.wait_running, truenas.nas_address, updates.socket.gethostname)
        truenas.nas_address, updates.socket.gethostname = (lambda: "192.0.2.7"), (lambda: "nas")
        out = io.StringIO()
        try:
            for state in ("RUNNING", "STOPPED"):
                truenas.wait_running = lambda name, state=state: state
                with contextlib.redirect_stdout(out):
                    updates.after_install("hop", {"ports": [{"port_number": 31000}]})
        finally:
            truenas.wait_running, truenas.nas_address, updates.socket.gethostname = real
        text = out.getvalue()
        self.assertIn("Open http://192.0.2.7:31000/  or  http://nas.local:31000/", text)
        self.assertIn("hop is running", text)
        self.assertIn("hop is installed but STOPPED", text)

    def test_offer_moves_pinned_app_to_newer_tag(self):
        saved = []
        real = (truenas.midclt, updates.save, updates.pull, ask.yes)
        truenas.midclt = lambda m, *p, **kw: {"image": {"repository": "r", "tag": "1.2.0"}, "envs": []}
        updates.save = lambda name, cfg, before, snapshot: saved.append((name, cfg["image"]["tag"], snapshot))
        updates.pull = lambda name: saved.append((name, "pulled"))
        ask.yes = lambda q, d=False: True
        try:
            versions.offer([("c", {"repo": "r", "from": "1.2.0", "to": "1.3.0"}),
                            ("a", {"repo": "r", "from": "latest", "to": "latest"})])
        finally:
            truenas.midclt, updates.save, updates.pull, ask.yes = real
            ask._said.clear()
        self.assertEqual(saved, [("c", "1.3.0", True), ("a", "pulled")])

    def test_snapshot_covers_only_the_apps_own_datasets(self):
        cfg = {"storage": [
            {"type": "host_path", "host_path_config": {"path": "/mnt/tank/apps/kuma/data"}},
            {"type": "host_path", "host_path_config": {"path": "/mnt/fast/kuma"}},
            {"type": "host_path", "host_path_config": {"path": "/mnt/tank/media/movies"}},
            {"type": "ix_volume", "ix_volume_config": {"dataset_name": "x"}}]}
        sent = []
        real = (truenas.midclt, truenas.dataset_exists)
        truenas.midclt = lambda m, *p, **kw: sent.append((m, p))
        truenas.dataset_exists = lambda ds: True
        try:
            snaps = updates.snapshot("kuma", cfg, stamp="dockhand-1")
        finally:
            truenas.midclt, truenas.dataset_exists = real
            ask._said.clear()
        self.assertEqual(snaps, ["fast/kuma@dockhand-1", "tank/apps/kuma@dockhand-1"])
        self.assertEqual([p[0]["dataset"] for m, p in sent], ["fast/kuma", "tank/apps/kuma"])
        self.assertTrue(all(p[0]["recursive"] for _, p in sent))

    def test_failed_update_rolls_back_settings_and_data_in_order(self):
        sent = []
        real = (truenas.midclt, truenas.update_app, truenas.wait_running, truenas.dataset_exists, ask.yes)
        truenas.midclt = lambda m, *p, **kw: sent.append(m)
        truenas.update_app = lambda name, values, sleep=None: (sent.append("app.update"), "STOPPED")[1]
        truenas.wait_running = lambda name: "RUNNING"
        truenas.dataset_exists = lambda ds: True
        ask.yes = lambda q, d=False: True
        before = {"storage": [{"type": "host_path", "host_path_config": {"path": "/mnt/tank/apps/kuma"}}]}
        try:
            kept = updates.save("kuma", {"new": 1}, before, snapshot=True)
        finally:
            truenas.midclt, truenas.update_app, truenas.wait_running, truenas.dataset_exists, ask.yes = real
            ask._said.clear()
        self.assertFalse(kept)
        self.assertEqual(sent, ["pool.snapshot.create", "app.update", "app.update", "app.stop",
                                "pool.snapshot.rollback", "app.start"])

    def test_newer_tag_keeps_the_shape(self):
        tags = ["1.9.0", "1.10.0", "1.10.0-alpine", "v2.0.0", "latest", "2.0"]
        self.assertEqual(registry.newer_tag("1.9.0", tags), "1.10.0")
        self.assertEqual(registry.newer_tag("1.9.0-alpine", tags), "1.10.0-alpine")
        self.assertIsNone(registry.newer_tag("latest", tags))
        self.assertIsNone(registry.newer_tag("1.10.0", tags))


if __name__ == "__main__":
    unittest.main()
