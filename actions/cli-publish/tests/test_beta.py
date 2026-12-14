import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import ThrowawayMongo, run_cli_publish
from stub_state import StubState

PASSWORD = "stub-password"
PLATFORMS = {
    "sdkcli": ["UNIVERSAL"],
    "sdkrs": ["LINUX_X32", "LINUX_ARM64", "MAC_X64", "MAC_ARM64", "WINDOWS_X64", "LINUX_X64"],
}
LOGIN = {"sdkcli": "sdkcli@sdkman.io", "sdkrs": "sdkrs@sdkman.io"}
VERSION = "0.8.1"
APPLICATION = {
    "betaCliVersion": "5.24.0",
    "stableCliVersion": "5.24.0",
    "betaNativeCliVersion": "0.8.0",
    "stableNativeCliVersion": "0.8.0",
}
BETA_FIELD = {"sdkcli": "betaCliVersion", "sdkrs": "betaNativeCliVersion"}


def row_url(candidate, platform):
    return f"https://example.org/{candidate}/{platform}.zip"


def rows_for(candidate, platforms=None):
    return "\n".join(f"{platform}={row_url(candidate, platform)}" for platform in platforms or PLATFORMS[candidate])


def reference_first(candidate):
    return PLATFORMS[candidate][-1:] + PLATFORMS[candidate][:-1]


class BetaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mongo = ThrowawayMongo().start()
        cls.addClassCleanup(cls.mongo.stop)

    def setUp(self):
        self.state = StubState(PASSWORD).start()
        self.addCleanup(self.state.stop)
        self.mongo.reset(APPLICATION)

    def seed(self, candidate, version, tags, platforms=None):
        for platform in platforms or PLATFORMS[candidate]:
            self.state.post_version(candidate, version, platform, row_url(candidate, platform), True, tags)

    def beta(self, candidate="sdkrs", **overrides):
        inputs = {
            "command": "beta",
            "candidate": candidate,
            "version": VERSION,
            "rows": rows_for(candidate, reference_first(candidate)),
            "password": PASSWORD,
            "mongo_url": self.mongo.url,
            "mongo_username": self.mongo.username,
            "mongo_password": self.mongo.password,
            "login_wait": "0",
        }
        inputs.update(overrides)
        return run_cli_publish(self.state, **inputs)

    def posts(self, path):
        return [r for r in self.state.journal if r["method"] == "POST" and r["path"] == path]

    def assert_refused(self, result, message):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(message, result.stderr)

    def assert_refused_before_any_request(self, result, message):
        self.assert_refused(result, message)
        self.assertEqual(self.state.journal, [])

    def assert_posted_nothing(self):
        self.assertEqual(self.posts("/versions"), [])

    def assert_mongo_unchanged(self):
        for field, value in APPLICATION.items():
            self.assertEqual(self.mongo.field(field), value, field)

    def test_posts_each_row_visible_and_tagged_latest(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.state.journal.clear()
                result = self.beta(candidate)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    sorted(post["body"]["platform"] for post in self.posts("/versions")), sorted(PLATFORMS[candidate])
                )
                for post in self.posts("/versions"):
                    platform = post["body"]["platform"]
                    self.assertEqual(
                        post["body"],
                        {
                            "candidate": candidate,
                            "version": VERSION,
                            "platform": platform,
                            "url": row_url(candidate, platform),
                            "visible": True,
                            "tags": ["latest"],
                        },
                    )
                    self.assertEqual(self.state.holder(candidate, "latest", platform)["version"], VERSION)

    def test_posts_the_reference_platform_last(self):
        self.assertEqual(self.beta("sdkrs").returncode, 0)
        posted = [post["body"]["platform"] for post in self.posts("/versions")]
        self.assertEqual(posted, PLATFORMS["sdkrs"])
        self.assertEqual(posted[-1], "LINUX_X64")

    def test_writes_no_outputs(self):
        self.assertEqual(self.beta(existing_output="earlier=kept\n").outputs, {"earlier": "kept"})

    def test_logs_in_once_with_the_candidates_own_login_before_any_write(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.state.journal.clear()
                self.assertEqual(self.beta(candidate).returncode, 0)
                logins = self.posts("/login")
                self.assertEqual([login["body"] for login in logins], [{"email": LOGIN[candidate], "password": PASSWORD}])
                first_write = next(i for i, r in enumerate(self.state.journal) if r["method"] == "POST")
                self.assertEqual(self.state.journal[first_write]["path"], "/login")
                self.assertTrue(all(r["method"] == "GET" for r in self.state.journal[:first_write]))

    def test_an_absent_latest_passes_the_guard(self):
        self.seed("sdkrs", "0.8.0", ["stable"])
        self.assertEqual(self.beta().returncode, 0)
        self.assertEqual(len(self.posts("/versions")), 6)

    def test_latest_on_the_same_version_passes_so_a_rerun_proceeds(self):
        self.seed("sdkrs", VERSION, ["latest"], PLATFORMS["sdkrs"][:3])
        self.assertEqual(self.beta().returncode, 0)
        self.assertEqual(len(self.posts("/versions")), 6)
        self.assertEqual(self.state.holder("sdkrs", "latest", "LINUX_X64")["version"], VERSION)

    def test_an_older_latest_moves_to_the_new_version(self):
        self.seed("sdkrs", "0.8.0", ["stable", "latest"])
        self.assertEqual(self.beta().returncode, 0)
        for platform in PLATFORMS["sdkrs"]:
            self.assertEqual(self.state.holder("sdkrs", "latest", platform)["version"], VERSION)
            self.assertEqual(self.state.row("sdkrs", "0.8.0", platform)["tags"], ["stable"])

    def test_a_newer_latest_on_any_platform_is_refused_before_login(self):
        for platform in PLATFORMS["sdkrs"]:
            with self.subTest(platform=platform):
                self.state.journal.clear()
                self.seed("sdkrs", "0.8.0", ["latest"])
                self.seed("sdkrs", "0.8.2", ["latest"], [platform])
                result = self.beta()
                self.assert_refused(result, f"latest at {platform} is 0.8.2, newer than {VERSION}")
                self.assertEqual({r["method"] for r in self.state.journal}, {"GET"})

    def test_a_newer_latest_for_sdkcli_is_refused_before_login(self):
        self.seed("sdkcli", "5.25.0", ["latest"])
        result = self.beta("sdkcli", version="5.24.9")
        self.assert_refused(result, "latest at UNIVERSAL is 5.25.0, newer than 5.24.9")
        self.assertEqual(self.posts("/login"), [])
        self.assert_posted_nothing()

    def test_the_guard_compares_versions_numerically(self):
        self.seed("sdkrs", "0.8.10", ["latest"])
        self.assert_refused(self.beta(version="0.8.9"), "newer than 0.8.9")
        self.assert_posted_nothing()
        self.assertEqual(self.beta(version="0.8.11").returncode, 0)
        self.assertEqual(self.state.holder("sdkrs", "latest", "LINUX_X64")["version"], "0.8.11")

    def test_the_guard_reads_latest_on_every_platform_with_a_cache_buster(self):
        self.assertEqual(self.beta().returncode, 0)
        reads = [r for r in self.state.journal if r["method"] == "GET"]
        self.assertEqual(sorted(r["query"]["platform"] for r in reads), sorted(PLATFORMS["sdkrs"]))
        self.assertEqual({r["path"] for r in reads}, {"/versions/sdkrs/tags/latest"})
        self.assertTrue(all(r["query"].get("_cb") for r in reads), reads)

    def test_a_malformed_latest_is_refused_before_login(self):
        self.seed("sdkrs", "0.8.1-rc1", ["latest"])
        self.assert_refused(self.beta(), "is not a bare X.Y.Z version")
        self.assertEqual(self.posts("/login"), [])

    def test_a_missing_input_is_refused_before_any_request(self):
        for name in ("version", "rows", "password", "mongo-url", "mongo-username", "mongo-password"):
            with self.subTest(name=name):
                self.assert_refused_before_any_request(self.beta(**{name.replace("-", "_"): None}), f"missing input {name}")

    def test_a_malformed_version_is_refused_before_any_request(self):
        for version in ("5.25.0-rc1", "v5.25.0", "05.1.0"):
            with self.subTest(version=version):
                self.assert_refused_before_any_request(self.beta(version=version), "not a bare X.Y.Z version")

    def test_rows_that_do_not_name_the_candidates_platforms_once_are_refused_before_any_request(self):
        sdkrs = PLATFORMS["sdkrs"]
        cases = {
            "a missing platform": ("sdkrs", rows_for("sdkrs", sdkrs[:-1]), "no row for LINUX_X64"),
            "a duplicate platform": ("sdkrs", rows_for("sdkrs", sdkrs + ["MAC_X64"]), "more than one row for MAC_X64"),
            "an unknown platform": ("sdkrs", rows_for("sdkrs", sdkrs + ["LINUX_X128"]), "'LINUX_X128' is not one of"),
            "another candidate's platform": ("sdkcli", rows_for("sdkrs", ["LINUX_X64"]), "'LINUX_X64' is not one of"),
            "an extra platform": ("sdkcli", rows_for("sdkcli") + "\n" + rows_for("sdkrs", ["MAC_X64"]), "'MAC_X64' is not one of"),
            "a lowercase platform": ("sdkcli", "universal=https://example.org/a.zip", "'universal' is not one of"),
            "a name holding another's": ("sdkrs", "LINUX_X32 LINUX_ARM64=https://example.org/a.zip", "is not one of"),
            "an http URL": ("sdkcli", "UNIVERSAL=http://example.org/a.zip", "row UNIVERSAL has no https:// URL"),
            "an empty URL": ("sdkcli", "UNIVERSAL=", "row UNIVERSAL has no https:// URL"),
            "a URL with a space": ("sdkcli", "UNIVERSAL=https://example.org/a b.zip", "row UNIVERSAL has no https:// URL"),
            "a row without a URL": ("sdkcli", "UNIVERSAL", "is not PLATFORM=URL"),
        }
        for name, (candidate, rows, message) in cases.items():
            with self.subTest(name):
                self.state.journal.clear()
                self.assert_refused_before_any_request(self.beta(candidate, rows=rows), message)

    def test_six_sdkrs_rows_ending_in_a_newline_post_one_row_per_platform(self):
        result = self.beta("sdkrs", rows=rows_for("sdkrs", reference_first("sdkrs")) + "\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([post["body"]["platform"] for post in self.posts("/versions")], PLATFORMS["sdkrs"])

    def test_a_blank_line_before_the_sdkcli_row_posts_one_row(self):
        result = self.beta("sdkcli", rows="\n" + rows_for("sdkcli"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([post["body"]["platform"] for post in self.posts("/versions")], ["UNIVERSAL"])

    def test_a_url_holding_an_equals_sign_is_posted_whole(self):
        url = "https://example.org/sdkman-cli.zip?token=a=b"
        self.assertEqual(self.beta("sdkcli", rows=f"UNIVERSAL={url}").returncode, 0)
        self.assertEqual(self.posts("/versions")[0]["body"]["url"], url)

    def test_a_third_row_503_stops_the_run_and_keeps_the_reference_platform_on_the_old_version(self):
        self.seed("sdkrs", "0.8.0", ["latest"])
        self.state.fail("POST", "/versions", 3, 503, "store is unavailable")
        result = self.beta()
        self.assert_refused(result, "post sdkrs 0.8.1 MAC_X64 -> HTTP 503")
        self.assertIn("store is unavailable", result.stderr)
        self.assertEqual(len(self.posts("/versions")), 3)
        self.assertEqual(self.state.holder("sdkrs", "latest", "LINUX_X64")["version"], "0.8.0")
        self.assertEqual(self.state.holder("sdkrs", "latest", "LINUX_X32")["version"], VERSION)

    def test_a_row_answered_with_anything_but_204_fails(self):
        self.state.fail("POST", "/versions", 1, 200)
        self.assert_refused(self.beta("sdkcli"), "post sdkcli 0.8.1 UNIVERSAL -> HTTP 200")

    def test_a_dropped_connection_on_a_row_fails_with_curls_error(self):
        self.state.fail("POST", "/versions", 2)
        result = self.beta()
        self.assert_refused(result, "curl: (52)")
        self.assertIn("HTTP 000", result.stderr)
        self.assertEqual(len(self.posts("/versions")), 2)

    def test_a_login_401_writes_nothing(self):
        result = self.beta(password="wrong-password")
        self.assert_refused(result, f"login {LOGIN['sdkrs']} -> HTTP 401")
        self.assertEqual(len(self.posts("/login")), 1)
        self.assert_posted_nothing()

    def test_a_login_without_a_token_writes_nothing(self):
        self.state.fail("POST", "/login", 1, 200, {})
        self.assert_refused(self.beta(), f"login {LOGIN['sdkrs']} returned no token")
        self.assert_posted_nothing()

    def test_a_login_429_waits_then_logs_in_once_more(self):
        self.state.fail("POST", "/login", 1, 429)
        result = self.beta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.posts("/login")), 2)
        self.assertEqual(len(self.posts("/versions")), 6)

    def test_a_second_login_429_fails_without_a_third_try(self):
        self.state.fail("POST", "/login", 1, 429)
        self.state.fail("POST", "/login", 2, 429)
        result = self.beta()
        self.assert_refused(result, f"login {LOGIN['sdkrs']} -> HTTP 429")
        self.assertEqual(len(self.posts("/login")), 2)
        self.assert_posted_nothing()

    def test_the_login_wait_defaults_to_61_seconds_and_follows_the_input(self):
        for login_wait, expected in ((None, "61"), ("7", "7")):
            with self.subTest(login_wait=login_wait), tempfile.TemporaryDirectory() as fake_bin:
                recorded = Path(fake_bin) / "slept"
                sleep = Path(fake_bin) / "sleep"
                sleep.write_text(f'#!/bin/sh\necho "$1" >>"{recorded}"\n')
                sleep.chmod(sleep.stat().st_mode | stat.S_IXUSR)
                self.state.fail("POST", "/login", 1, 429)
                with mock.patch.dict(os.environ, {"PATH": f"{fake_bin}:{os.environ['PATH']}"}):
                    result = self.beta(login_wait=login_wait)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(recorded.read_text().split(), [expected])

    def test_sets_only_the_candidates_beta_field_to_the_version(self):
        for candidate, version in (("sdkrs", "0.8.1"), ("sdkcli", "5.24.1")):
            with self.subTest(candidate=candidate):
                self.mongo.reset(APPLICATION)
                self.assertEqual(self.beta(candidate, version=version).returncode, 0)
                for field, value in APPLICATION.items():
                    expected = version if field == BETA_FIELD[candidate] else value
                    self.assertEqual(self.mongo.field(field), expected, field)

    def test_a_rerun_with_the_field_already_set_still_matches_the_document(self):
        self.mongo.reset({**APPLICATION, "betaNativeCliVersion": VERSION})
        result = self.beta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.posts("/versions")), 6)

    def test_mongo_is_written_after_the_login_and_before_the_first_row(self):
        self.state.fail("POST", "/versions", 1, 503)
        self.assert_refused(self.beta(), "post sdkrs 0.8.1 LINUX_X32 -> HTTP 503")
        self.assertEqual(self.mongo.field("betaNativeCliVersion"), VERSION)
        self.state.journal.clear()
        self.mongo.reset(APPLICATION)
        self.assert_refused(self.beta(password="wrong-password"), f"login {LOGIN['sdkrs']} -> HTTP 401")
        self.assert_mongo_unchanged()

    def test_a_newer_latest_leaves_mongo_unchanged(self):
        self.seed("sdkrs", "0.8.2", ["latest"])
        self.assert_refused(self.beta(), "newer than 0.8.1")
        self.assert_mongo_unchanged()

    def test_an_update_matching_no_document_stops_before_any_row(self):
        self.mongo.reset()
        result = self.beta()
        self.assert_refused(result, "mongo write of betaNativeCliVersion matched 0 documents, expected exactly 1")
        self.assertEqual(len(self.posts("/login")), 1)
        self.assert_posted_nothing()

    def test_an_update_matching_two_documents_stops_before_any_row(self):
        self.mongo.reset({}, {})
        result = self.beta()
        self.assert_refused(result, "mongo write of betaNativeCliVersion matched 2 documents, expected exactly 1")
        self.assert_posted_nothing()

    def test_a_wrong_mongo_password_stops_before_any_row(self):
        result = self.beta(mongo_password="0badc0ffee")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("mongo write of betaNativeCliVersion failed", result.stderr)
        self.assert_posted_nothing()
        self.assert_mongo_unchanged()

    def test_a_failed_mongo_write_prints_no_shell_output(self):
        result = self.beta(mongo_password="0badc0ffee")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Authentication", result.stdout + result.stderr)

    def test_a_shell_exiting_non_zero_fails_even_after_printing_one_match(self):
        with tempfile.TemporaryDirectory() as fake_bin:
            docker = Path(fake_bin) / "docker"
            docker.write_text("#!/bin/sh\necho matched=1\necho shell-noise\nexit 3\n")
            docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
            with mock.patch.dict(os.environ, {"PATH": f"{fake_bin}:{os.environ['PATH']}"}):
                result = self.beta()
        self.assert_refused(result, "mongo write of betaNativeCliVersion failed: the shell exited 3")
        self.assertNotIn("shell-noise", result.stdout + result.stderr)
        self.assert_posted_nothing()

    def test_a_failed_write_prints_neither_the_password_nor_the_token(self):
        self.state.fail("POST", "/versions", 1, 500, "boom")
        result = self.beta()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(self.state.tokens)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
