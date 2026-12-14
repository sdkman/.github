import re
import subprocess
import unittest

from harness import ThrowawayMongo

SET_BETA = "print('matched=' + db.application.updateMany({}, {$set: {betaNativeCliVersion: '9.9.9'}}).matchedCount)"


def labelled_containers():
    listing = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={ThrowawayMongo.LABEL}"],
        capture_output=True, text=True, check=True,
    )
    return set(listing.stdout.split())


def mongo_shell(url, *credentials, script=SET_BETA):
    return subprocess.run(
        ["docker", "run", "--rm", "--network", "host", ThrowawayMongo.IMAGE, "mongo", url, *credentials,
         "--quiet", "--eval", script],
        capture_output=True, text=True, timeout=60,
    )


class ThrowawayMongoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mongo = ThrowawayMongo().start()
        cls.addClassCleanup(cls.mongo.stop)

    def setUp(self):
        self.mongo.reset({"betaNativeCliVersion": "1.0.0"})

    def as_user(self, password=None, script=SET_BETA):
        return mongo_shell(
            self.mongo.url,
            f"--username={self.mongo.username}", f"--password={password or self.mongo.password}",
            script=script,
        )

    def test_url_names_a_loopback_port_and_the_sdkman_database(self):
        self.assertRegex(self.mongo.url, r"^127\.0\.0\.1:[0-9]+/sdkman$")

    def test_an_update_with_the_url_and_user_changes_the_application_document(self):
        update = self.as_user()

        self.assertEqual(0, update.returncode, update.stderr)
        self.assertIn("matched=1", update.stdout)
        self.assertEqual("9.9.9", self.mongo.field("betaNativeCliVersion"))

    def test_a_wrong_password_is_refused_and_writes_nothing(self):
        update = self.as_user(password="wrong")

        self.assertNotEqual(0, update.returncode)
        self.assertEqual("1.0.0", self.mongo.field("betaNativeCliVersion"))

    def test_a_connection_without_credentials_cannot_write(self):
        update = mongo_shell(self.mongo.url)

        self.assertNotIn("matched=1", update.stdout)
        self.assertEqual("1.0.0", self.mongo.field("betaNativeCliVersion"))

    def test_reset_replaces_the_collection(self):
        self.mongo.reset({"stableNativeCliVersion": "2.0.0"})

        self.assertIsNone(self.mongo.field("betaNativeCliVersion"))
        self.assertEqual("2.0.0", self.mongo.field("stableNativeCliVersion"))

    def test_reset_without_documents_leaves_nothing_to_update(self):
        self.mongo.reset()

        update = self.as_user()

        self.assertEqual(0, update.returncode, update.stderr)
        self.assertIn("matched=0", update.stdout)

    def test_field_of_an_absent_field_is_none(self):
        self.assertIsNone(self.mongo.field("stableNativeCliVersion"))

    def test_field_fails_when_there_are_two_documents(self):
        self.mongo.reset({"betaNativeCliVersion": "1.0.0"}, {"betaNativeCliVersion": "1.0.1"})

        with self.assertRaisesRegex(RuntimeError, "found 2"):
            self.mongo.field("betaNativeCliVersion")

    def test_field_fails_when_there_is_no_document(self):
        self.mongo.reset()

        with self.assertRaisesRegex(RuntimeError, "found 0"):
            self.mongo.field("betaNativeCliVersion")


class ThrowawayMongoLifecycleTest(unittest.TestCase):
    def test_stop_removes_the_labelled_container_and_may_repeat(self):
        before = labelled_containers()
        mongo = ThrowawayMongo().start()
        running = labelled_containers() - before
        mongo.stop()
        mongo.stop()

        self.assertEqual(1, len(running))
        self.assertEqual(before, labelled_containers())

    def test_a_start_that_gets_no_ping_removes_the_container(self):
        before = labelled_containers()

        with self.assertRaises(TimeoutError):
            ThrowawayMongo().start(timeout=0)

        self.assertEqual(before, labelled_containers())

    def test_each_instance_has_its_own_port_and_password(self):
        with ThrowawayMongo() as first, ThrowawayMongo() as second:
            self.assertNotEqual(first.url, second.url)
            self.assertNotEqual(first.password, second.password)
            self.assertRegex(first.password, re.compile(r"^[0-9a-f]{32}$"))


if __name__ == "__main__":
    unittest.main()
