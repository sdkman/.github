import unittest

from harness import PASSWORD, PLATFORMS, REFERENCE, run_cli_publish
from stub_state import StubState


class PlanPromoteTest(unittest.TestCase):
    def setUp(self):
        self.state = StubState(PASSWORD).start()
        self.addCleanup(self.state.stop)

    def seed(self, candidate, version, tags, platforms=None):
        for platform in platforms or PLATFORMS[candidate]:
            url = f"https://example.org/{candidate}/{version}/{platform}.zip"
            self.state.post_version(candidate, version, platform, url, True, tags)

    def plan(self, candidate="sdkrs", **inputs):
        return run_cli_publish(self.state, command="plan-promote", candidate=candidate, **inputs)

    def assert_plan(self, result, target, stable, kind):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.outputs, {"target": target, "stable": stable, "kind": kind})

    def test_forward_to_the_version_latest_points_at(self):
        self.seed("sdkrs", "0.8.0", ["stable", "latest"])
        self.seed("sdkrs", "0.8.1", ["latest"])
        self.assert_plan(self.plan(), "0.8.1", "0.8.0", "forward")

    def test_absent_stable_is_forward(self):
        self.seed("sdkrs", "0.8.1", ["latest"])
        self.assert_plan(self.plan(), "0.8.1", "none", "forward")

    def test_the_version_stable_points_at_is_a_no_op(self):
        self.seed("sdkrs", "0.8.0", ["stable", "latest"])
        self.assert_plan(self.plan(version="0.8.0"), "0.8.0", "0.8.0", "no-op")

    def test_an_older_version_than_stable_is_a_rollback(self):
        self.seed("sdkrs", "0.8.0", [])
        self.seed("sdkrs", "0.8.1", ["stable", "latest"])
        self.assert_plan(self.plan(version="0.8.0"), "0.8.0", "0.8.1", "rollback")

    def test_native_versions_compare_numerically(self):
        self.seed("sdkrs", "0.8.9", ["stable"])
        self.seed("sdkrs", "0.8.10", ["latest"])
        self.assert_plan(self.plan(), "0.8.10", "0.8.9", "forward")
        self.assert_plan(self.plan(version="0.8.9"), "0.8.9", "0.8.9", "no-op")

    def test_bash_versions_compare_numerically(self):
        self.seed("sdkcli", "5.25.9", ["stable"])
        self.seed("sdkcli", "5.25.10", ["latest"])
        self.assert_plan(self.plan("sdkcli"), "5.25.10", "5.25.9", "forward")
        self.seed("sdkcli", "5.25.10", ["stable"])
        self.assert_plan(self.plan("sdkcli", version="5.25.9"), "5.25.9", "5.25.10", "rollback")

    def test_a_higher_major_outranks_a_higher_minor_and_patch(self):
        self.seed("sdkrs", "0.9.9", ["stable"])
        self.seed("sdkrs", "1.0.0", ["latest"])
        self.assert_plan(self.plan(), "1.0.0", "0.9.9", "forward")
        self.seed("sdkrs", "1.0.0", ["stable"])
        self.assert_plan(self.plan(version="0.9.9"), "0.9.9", "1.0.0", "rollback")

    def test_a_given_version_wins_over_latest(self):
        self.seed("sdkrs", "0.8.0", ["stable"])
        self.seed("sdkrs", "0.8.1", [])
        self.seed("sdkrs", "0.8.2", ["latest"])
        self.assert_plan(self.plan(version="0.8.1"), "0.8.1", "0.8.0", "forward")

    def test_absent_latest_with_a_given_version_still_plans(self):
        self.seed("sdkrs", "0.8.0", ["stable"])
        self.seed("sdkrs", "0.8.1", [])
        self.assert_plan(self.plan(version="0.8.1"), "0.8.1", "0.8.0", "forward")

    def test_absent_latest_without_a_version_fails(self):
        self.seed("sdkrs", "0.8.0", ["stable"])
        result = self.plan()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no version given", result.stderr)
        self.assertEqual(result.outputs, {})

    def test_a_missing_row_on_one_platform_fails(self):
        self.seed("sdkrs", "0.8.0", ["stable"])
        self.seed("sdkrs", "0.8.1", ["latest"], PLATFORMS["sdkrs"][:-2] + ["LINUX_X64"])
        result = self.plan()
        self.assertEqual(result.returncode, 1)
        self.assertIn("WINDOWS_X64", result.stderr)
        self.assertIn("HTTP 404", result.stderr)
        self.assertEqual(result.outputs, {})

    def test_reads_both_tags_at_the_reference_platform_only(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.state.journal.clear()
                self.seed(candidate, "1.0.0", ["stable", "latest"])
                self.assertEqual(self.plan(candidate).returncode, 0)
                tag_reads = [r for r in self.state.journal if "/tags/" in r["path"]]
                self.assertEqual(
                    [(r["path"], r["query"]["platform"]) for r in tag_reads],
                    [(f"/versions/{candidate}/tags/{tag}", REFERENCE[candidate]) for tag in ("latest", "stable")],
                )

    def test_reads_the_target_row_on_every_platform(self):
        for candidate in ("sdkcli", "sdkrs"):
            with self.subTest(candidate=candidate):
                self.state.journal.clear()
                self.seed(candidate, "1.0.0", ["stable", "latest"])
                self.assertEqual(self.plan(candidate).returncode, 0)
                row_reads = [r for r in self.state.journal if r["path"] == f"/versions/{candidate}/1.0.0"]
                self.assertEqual(sorted(r["query"]["platform"] for r in row_reads), sorted(PLATFORMS[candidate]))

    def test_every_read_carries_its_own_cache_buster(self):
        self.seed("sdkrs", "0.8.1", ["latest"])
        self.assertEqual(self.plan().returncode, 0)
        busters = [r["query"].get("_cb") for r in self.state.journal]
        self.assertTrue(all(busters), busters)
        self.assertEqual(len(set(busters)), len(busters))

    def test_only_reads_and_never_logs_in(self):
        self.seed("sdkrs", "0.8.1", ["latest"])
        self.assertEqual(self.plan().returncode, 0)
        self.assertTrue(self.state.journal)
        self.assertEqual({r["method"] for r in self.state.journal}, {"GET"})

    def test_appends_to_the_outputs_file(self):
        self.seed("sdkrs", "0.8.1", ["latest"])
        result = self.plan(existing_output="earlier=kept\n")
        self.assertEqual(result.outputs, {"earlier": "kept", "target": "0.8.1", "stable": "none", "kind": "forward"})


class HarnessSecretsTest(unittest.TestCase):
    def setUp(self):
        self.state = StubState(PASSWORD).start()
        self.addCleanup(self.state.stop)

    def test_fails_on_output_holding_the_password(self):
        with self.assertRaisesRegex(AssertionError, "password"):
            run_cli_publish(self.state, command="plan-promote", candidate="hunter2-secret", password="hunter2-secret")

    def test_fails_on_output_holding_the_mongo_password(self):
        with self.assertRaisesRegex(AssertionError, "the mongo_password input"):
            run_cli_publish(
                self.state, command="plan-promote", candidate="mongo-secret", mongo_password="mongo-secret"
            )

    def test_fails_on_output_holding_the_mongo_url(self):
        with self.assertRaisesRegex(AssertionError, "the mongo_url input"):
            run_cli_publish(
                self.state, command="plan-promote", candidate="mongo.example.org", mongo_url="mongo.example.org"
            )

    def test_fails_on_output_holding_a_stub_token(self):
        token = self.state.login("sdkrs@sdkman.io", PASSWORD)
        with self.assertRaisesRegex(AssertionError, "token"):
            run_cli_publish(self.state, command="plan-promote", candidate=token)

    def test_refuses_to_run_without_a_state_url(self):
        with self.assertRaises(ValueError):
            run_cli_publish(command="plan-promote", candidate="sdkrs")


if __name__ == "__main__":
    unittest.main()
