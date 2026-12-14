"""Real compose files from well-known projects (saved in tests/fixtures), run through the steps of an install.
They catch what made-up examples miss. No network: the files are read from disk."""
import os
import sys
import unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from dockhand import companions, compose, truenas  # noqa: E402
from test_dockhand import FORM_IMAGE_KEYS, FORM_KEYS  # noqa: E402


def load(name):
    with open(os.path.join(HERE, "fixtures", name)) as f:
        return f.read()


def walk(name, answers=None):
    """What an install would pick: main service, its companions, the values asked, and each service's spec."""
    text = load(name)
    shape = compose.active(compose.load_services(compose.substitute(text, {})))
    main = compose.service_menu(shape)[1][compose.service_menu(shape)[2]] if len(shape) > 1 else next(iter(shape))
    needs = companions.find(shape, main)
    raw = "\n".join(compose.carried_text(compose.load_services(text), s) for s in [main] + needs)
    asked = compose.variables_without_default(raw)
    filled = {v: (answers or {}).get(v, "x") for v in asked}
    services = compose.use_dotenv(compose.load_services(compose.substitute(text, filled)), filled)
    specs = {s: compose.to_spec(s, services[s]) for s in [main] + needs}
    return main, needs, asked, specs


class RealComposeTests(unittest.TestCase):
    def test_every_file_gives_form_values_truenas_knows(self):
        for name in sorted(os.listdir(os.path.join(HERE, "fixtures"))):
            with self.subTest(name):
                main, needs, _, specs = walk(name)
                for spec in specs.values():
                    values = truenas.build_values(spec, tz="UTC", uid=568, gid=568, ports=[], storage=[],
                                                  env=spec["env"], custom_user=True)
                    self.assertNotIn("TZ", [e["name"] for e in values["envs"]])  # TrueNAS has a TZ field of its own
                    self.assertLessEqual(set(values), FORM_KEYS)
                    self.assertLessEqual(set(values["image"]), FORM_IMAGE_KEYS)

    def test_familyfi_app_with_its_database(self):
        main, needs, asked, specs = walk("familyfi.yml")
        self.assertEqual((main, needs, asked), ("app", ["db"], ["POSTGRES_PASSWORD"]))  # watchtower left out
        self.assertEqual(specs["db"]["repository"], "postgres")

    def test_immich_server_gets_the_values_it_reads_from_env(self):
        main, needs, asked, specs = walk("immich.yml", {"DB_PASSWORD": "secret"})
        self.assertEqual((main, needs), ("immich-server", ["redis", "database"]))
        self.assertEqual(specs["immich-server"]["env"].get("DB_PASSWORD"), "secret")  # read via env_file: .env
        self.assertEqual(specs["database"]["env"].get("POSTGRES_PASSWORD"), "secret")
        self.assertFalse(any("env_file" in n for n in specs["immich-server"]["notes"]))
        self.assertTrue(any("digest pin" in n for n in specs["database"]["notes"]))

    def test_paperless_keeps_its_own_env_file_note(self):
        main, needs, _, specs = walk("paperless.yml")
        self.assertEqual((main, needs), ("webserver", ["broker", "db"]))
        self.assertTrue(any("env_file" in n for n in specs["webserver"]["notes"]))  # docker-compose.env isn't asked

    def test_single_container_apps(self):
        for name, main, ports in (("uptime-kuma.yml", "uptime-kuma", [3001]), ("sonarr.yml", "sonarr", [8989]),
                                  ("jellyfin.yml", "jellyfin", [8096, 8920, 7359, 1900])):
            with self.subTest(name):
                got_main, needs, _, specs = walk(name)
                self.assertEqual((got_main, needs), (main, []))
                self.assertEqual([p[1] for p in specs[main]["ports"]], ports)


if __name__ == "__main__":
    unittest.main()
