import unittest

from harness import (
    APPLICATION,
    LOGIN,
    PASSWORD,
    PLATFORMS,
    REFERENCE,
    RefusalAssertions,
    ThrowawayMongo,
    row_url,
    run_cli_publish,
)
from stub_state import StubState

STABLE_FIELD = {"sdkcli": "stableCliVersion", "sdkrs": "stableNativeCliVersion"}
CURRENT = {"sdkcli": "5.24.0", "sdkrs": "0.8.0"}
TARGET = {"sdkcli": "5.24.1", "sdkrs": "0.8.1"}


class PromoteTest(RefusalAssertions, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mongo = ThrowawayMongo().start()
        cls.addClassCleanup(cls.mongo.stop)

    def setUp(self):
        self.start_state()
        self.mongo.reset(APPLICATION)

    def start_state(self):
        self.state = StubState(PASSWORD).start()
        self.addCleanup(self.state.stop)

    def seed(self, candidate, version, tags, platforms=None):
        for platform in platforms or PLATFORMS[candidate]:
            self.state.post_version(candidate, version, platform, row_url(candidate, platform), True, tags)

    def seed_release(self, candidate="sdkrs"):
        self.seed(candidate, CURRENT[candidate], ["stable"])
        self.seed(candidate, TARGET[candidate], ["latest"])

    def promote(self, candidate="sdkrs", **overrides):
        inputs = {
            "command": "promote",
            "candidate": candidate,
            "version": TARGET[candidate],
            "expected_stable": CURRENT[candidate],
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

    def tagged_platforms(self):
        return [post["body"]["platform"] for post in self.posts("/versions/tags")]

    def assert_refused_before_login(self, result, message):
        self.assert_refused(result, message)
        self.assertEqual({r["method"] for r in self.state.journal}, {"GET"})
        self.assert_mongo_unchanged()

    def assert_nothing_tagged(self):
        self.assertEqual(self.posts("/versions/tags"), [])

    def assert_mongo_unchanged(self):
        for field, value in APPLICATION.items():
            self.assertEqual(self.mongo.field(field), value, field)

    def test_forward_moves_stable_onto_the_target_on_every_platform(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.state.journal.clear()
                self.seed_release(candidate)
                result = self.promote(candidate)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(sorted(self.tagged_platforms()), sorted(PLATFORMS[candidate]))
                for post in self.posts("/versions/tags"):
                    platform = post["body"]["platform"]
                    self.assertEqual(
                        post["body"],
                        {"candidate": candidate, "version": TARGET[candidate], "platform": platform, "tag": "stable"},
                    )
                    self.assertEqual(self.state.holder(candidate, "stable", platform)["version"], TARGET[candidate])
                    self.assertEqual(self.state.row(candidate, CURRENT[candidate], platform)["tags"], [])

    def test_a_promote_assigns_stable_and_nothing_else(self):
        self.seed_release()
        self.assertEqual(self.promote().returncode, 0)
        self.assertEqual(self.posts("/versions"), [])
        for platform in PLATFORMS["sdkrs"]:
            self.assertEqual(sorted(self.state.row("sdkrs", "0.8.1", platform)["tags"]), ["latest", "stable"])

    def test_writes_no_outputs(self):
        self.seed_release()
        self.assertEqual(self.promote(existing_output="earlier=kept\n").outputs, {"earlier": "kept"})

    def test_assigns_stable_on_the_reference_platform_last(self):
        self.seed_release()
        self.assertEqual(self.promote().returncode, 0)
        self.assertEqual(self.tagged_platforms(), PLATFORMS["sdkrs"])
        self.assertEqual(self.tagged_platforms()[-1], "LINUX_X64")

    def test_expected_none_promotes_a_candidate_with_no_stable(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.state.journal.clear()
                self.seed(candidate, TARGET[candidate], ["latest"])
                result = self.promote(candidate, expected_stable="none")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    self.state.holder(candidate, "stable", REFERENCE[candidate])["version"], TARGET[candidate]
                )

    def test_sets_only_the_candidates_stable_field_to_the_version(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.mongo.reset(APPLICATION)
                self.seed_release(candidate)
                self.assertEqual(self.promote(candidate).returncode, 0)
                for field, value in APPLICATION.items():
                    expected = TARGET[candidate] if field == STABLE_FIELD[candidate] else value
                    self.assertEqual(self.mongo.field(field), expected, field)

    def test_a_rollback_moves_stable_back_and_sets_the_older_version_in_mongo(self):
        self.mongo.reset({**APPLICATION, "stableNativeCliVersion": "0.8.1"})
        self.seed("sdkrs", "0.8.0", [])
        self.seed("sdkrs", "0.8.1", ["stable", "latest"])
        result = self.promote(version="0.8.0", expected_stable="0.8.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.mongo.field("stableNativeCliVersion"), "0.8.0")
        self.assertEqual(self.state.holder("sdkrs", "stable", "LINUX_X64")["version"], "0.8.0")
        self.assertEqual(self.state.holder("sdkrs", "latest", "LINUX_X64")["version"], "0.8.1")

    def test_the_version_stable_already_holds_is_promoted_again(self):
        self.mongo.reset({**APPLICATION, "stableNativeCliVersion": "0.8.1"})
        self.seed("sdkrs", "0.8.1", ["stable", "latest"])
        result = self.promote(expected_stable="0.8.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.posts("/versions/tags")), 6)

    def test_a_rerun_after_a_lost_answer_completes_the_promote(self):
        self.seed("sdkrs", CURRENT["sdkrs"], [])
        self.seed("sdkrs", TARGET["sdkrs"], ["stable", "latest"])
        result = self.promote(expected_stable=CURRENT["sdkrs"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.posts("/versions/tags")), 6)
        self.assertEqual(self.mongo.field("stableNativeCliVersion"), TARGET["sdkrs"])

    def test_a_rerun_after_a_lost_answer_with_expected_none_completes(self):
        self.seed("sdkrs", TARGET["sdkrs"], ["stable"])
        result = self.promote(expected_stable="none")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.posts("/versions/tags")), 6)

    def test_logs_in_once_with_the_candidates_own_login_before_any_write(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.state.journal.clear()
                self.seed_release(candidate)
                self.assertEqual(self.promote(candidate).returncode, 0)
                self.assertEqual(
                    [login["body"] for login in self.posts("/login")], [{"email": LOGIN[candidate], "password": PASSWORD}]
                )
                first_write = next(i for i, r in enumerate(self.state.journal) if r["method"] == "POST")
                self.assertEqual(self.state.journal[first_write]["path"], "/login")

    def test_the_guards_read_stable_then_the_target_on_every_platform_with_a_cache_buster(self):
        self.seed_release()
        self.assertEqual(self.promote().returncode, 0)
        reads = [r for r in self.state.journal if r["method"] == "GET"]
        self.assertEqual(
            [(r["path"], r["query"]["platform"]) for r in reads],
            [("/versions/sdkrs/tags/stable", "LINUX_X64")] + [("/versions/sdkrs/0.8.1", p) for p in PLATFORMS["sdkrs"]],
        )
        for read in reads:
            self.assertTrue(read["query"].get("_cb"), read)

    def test_a_missing_input_is_refused_before_any_request(self):
        for name in ("version", "password", "mongo-url", "mongo-username", "mongo-password", "expected-stable"):
            with self.subTest(name=name):
                self.seed_release()
                result = self.promote(**{name.replace("-", "_"): None})
                self.assert_refused_before_any_request(result, f"missing input {name}")

    def test_a_malformed_version_or_expected_stable_is_refused_before_any_request(self):
        for name in ("version", "expected_stable"):
            for value in ("5.25.0-rc1", "v5.25.0", "05.1.0", "None", "0.8"):
                with self.subTest(name=name, value=value):
                    self.seed_release()
                    result = self.promote(**{name: value})
                    self.assert_refused_before_any_request(result, "is not a bare X.Y.Z version")

    def test_a_stable_that_moved_is_refused_before_login(self):
        cases = {
            "another version": ("0.8.2", "0.8.0", "stable at LINUX_X64 is 0.8.2, expected 0.8.0"),
            "set when none is expected": ("0.8.0", "none", "stable at LINUX_X64 is 0.8.0, expected none"),
            "absent when a version is expected": (None, "0.8.0", "stable at LINUX_X64 is absent, expected 0.8.0"),
        }
        for name, (holder, expected, message) in cases.items():
            with self.subTest(name):
                self.start_state()
                self.seed("sdkrs", TARGET["sdkrs"], ["latest"])
                if holder:
                    self.seed("sdkrs", holder, ["stable"])
                self.assert_refused_before_login(self.promote(expected_stable=expected), message)
                self.assert_nothing_tagged()

    def test_a_malformed_stable_is_refused_before_login(self):
        self.seed("sdkrs", TARGET["sdkrs"], ["latest"])
        self.seed("sdkrs", "0.8.0-rc1", ["stable"])
        self.assert_refused_before_login(self.promote(), "is not a bare X.Y.Z version")

    def test_a_target_row_missing_on_one_platform_is_refused_before_login(self):
        self.seed("sdkrs", CURRENT["sdkrs"], ["stable"])
        self.seed("sdkrs", TARGET["sdkrs"], ["latest"], [p for p in PLATFORMS["sdkrs"] if p != "MAC_X64"])
        self.assert_refused_before_login(self.promote(), "read sdkrs 0.8.1 row at MAC_X64 -> HTTP 404")
        self.assert_nothing_tagged()
        self.assertEqual(self.state.holder("sdkrs", "stable", "LINUX_X64")["version"], "0.8.0")

    def test_a_missing_target_is_refused_before_login_and_leaves_mongo_untouched(self):
        self.seed("sdkrs", CURRENT["sdkrs"], ["stable"])
        self.assert_refused_before_login(self.promote(), "read sdkrs 0.8.1 row at LINUX_X32 -> HTTP 404")
        self.assert_nothing_tagged()

    def test_a_failed_target_read_is_refused_before_login(self):
        self.seed_release()
        self.state.fail("GET", "/versions/sdkrs/0.8.1", 1, 503, "store is unavailable")
        result = self.promote()
        self.assert_refused_before_login(result, "read sdkrs 0.8.1 row at LINUX_X32 -> HTTP 503")
        self.assertIn("store is unavailable", result.stderr)

    def test_a_third_tag_write_503_stops_the_run_and_a_rerun_completes_it(self):
        self.seed_release()
        self.state.fail("POST", "/versions/tags", 3, 503, "store is unavailable")
        result = self.promote()
        self.assert_refused(result, "tag sdkrs 0.8.1 MAC_X64 stable -> HTTP 503")
        self.assertIn("store is unavailable", result.stderr)
        self.assertEqual(len(self.posts("/versions/tags")), 3)
        self.assertEqual(self.state.holder("sdkrs", "stable", "LINUX_X64")["version"], "0.8.0")
        self.assertEqual(self.promote().returncode, 0)
        for platform in PLATFORMS["sdkrs"]:
            self.assertEqual(self.state.holder("sdkrs", "stable", platform)["version"], "0.8.1")

    def test_a_tag_write_answered_with_anything_but_204_fails(self):
        self.seed_release("sdkcli")
        self.state.fail("POST", "/versions/tags", 1, 200)
        self.assert_refused(self.promote("sdkcli"), "tag sdkcli 5.24.1 UNIVERSAL stable -> HTTP 200")

    def test_a_dropped_connection_on_a_tag_write_fails_with_curls_error(self):
        self.seed_release()
        self.state.fail("POST", "/versions/tags", 2)
        result = self.promote()
        self.assert_refused(result, "curl: (52)")
        self.assertEqual(len(self.posts("/versions/tags")), 2)

    def test_a_dropped_connection_on_the_first_tag_write_fails_without_printing_the_login_answer(self):
        self.seed_release()
        self.state.fail("POST", "/versions/tags", 1)
        result = self.promote()
        self.assert_refused(result, "tag sdkrs 0.8.1 LINUX_X32 stable -> HTTP 000")
        self.assertEqual(len(self.posts("/versions/tags")), 1)

    def test_a_login_401_writes_nothing(self):
        self.seed_release()
        result = self.promote(password="wrong-password")
        self.assert_refused(result, f"login {LOGIN['sdkrs']} -> HTTP 401")
        self.assertEqual(len(self.posts("/login")), 1)
        self.assert_nothing_tagged()
        self.assert_mongo_unchanged()

    def test_a_login_429_waits_then_logs_in_once_more(self):
        self.seed_release()
        self.state.fail("POST", "/login", 1, 429)
        self.assertEqual(self.promote().returncode, 0)
        self.assertEqual(len(self.posts("/login")), 2)
        self.assertEqual(len(self.posts("/versions/tags")), 6)

    def test_mongo_is_written_after_the_login_and_before_the_first_tag_write(self):
        self.seed_release()
        self.state.fail("POST", "/versions/tags", 1, 503)
        self.assert_refused(self.promote(), "tag sdkrs 0.8.1 LINUX_X32 stable -> HTTP 503")
        self.assertEqual(self.mongo.field("stableNativeCliVersion"), "0.8.1")
        self.state.journal.clear()
        self.mongo.reset(APPLICATION)
        self.assert_refused(self.promote(password="wrong-password"), f"login {LOGIN['sdkrs']} -> HTTP 401")
        self.assert_mongo_unchanged()

    def test_an_update_matching_no_document_stops_before_any_tag_write(self):
        self.seed_release()
        self.mongo.reset()
        result = self.promote()
        self.assert_refused(result, "mongo write of stableNativeCliVersion matched 0 documents, expected exactly 1")
        self.assertEqual(len(self.posts("/login")), 1)
        self.assert_nothing_tagged()

    def test_an_update_matching_two_documents_stops_before_any_tag_write(self):
        self.seed_release()
        self.mongo.reset({}, {})
        result = self.promote()
        self.assert_refused(result, "mongo write of stableNativeCliVersion matched 2 documents, expected exactly 1")
        self.assert_nothing_tagged()

    def test_a_wrong_mongo_password_stops_before_any_tag_write(self):
        self.seed_release()
        result = self.promote(mongo_password="0badc0ffee")
        self.assert_refused(result, "mongo write of stableNativeCliVersion failed")
        self.assert_nothing_tagged()
        self.assert_mongo_unchanged()

    def test_a_failed_write_prints_neither_the_password_nor_the_token(self):
        self.seed_release()
        self.state.fail("POST", "/versions/tags", 1, 500, "boom")
        result = self.promote()
        self.assertEqual(result.returncode, 1)
        self.assertTrue(self.state.tokens)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
