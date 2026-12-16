import isolate  # noqa: F401  (must come first: temporary database)
"""
Tests for finding and testing nearby images. Docker Hub and the Docker daemon are faked.
"""

import json
import os
import sys
import unittest
from unittest import mock

import docker

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel.recovery import imagesearch  # noqa: E402


class FakeImages:
    """Docker's `images` API with a few known images. `down` makes every lookup fail like no network."""

    def __init__(self, existing, search_results=(), down=False):
        self.existing = set(existing)
        self.search_results = list(search_results)
        self.down = down
        self.pulled = []
        self.searched = []

    def search(self, term, limit=None):
        self.searched.append(term)
        if self.down:
            raise OSError("no network")
        return [item for item in self.search_results if term in item["name"]]

    def get_registry_data(self, reference):
        if self.down:
            raise OSError("no network")
        if reference not in self.existing:
            raise docker.errors.NotFound("manifest unknown")
        return mock.Mock()

    def pull(self, reference):
        self.pulled.append(reference)


def client_with(**options):
    client = mock.Mock()
    client.images = FakeImages(**options)
    return client


def hub(name, official=True, stars=0):
    return {"name": name, "is_official": official, "star_count": stars, "description": "d"}


def no_tags(repo, hint=""):
    return []


class FindAlternativesTests(unittest.TestCase):

    def test_a_typo_in_the_name_offers_the_real_image_with_the_same_tag(self):
        client = client_with(existing=["nginx:1.25"], search_results=[hub("nginx", stars=20000)])
        result = imagesearch.find_alternatives(client, "nginxx:1.25", no_tags)

        self.assertEqual(result["status"], "found")
        self.assertEqual([item["image"] for item in result["candidates"]], ["nginx:1.25"])
        first = result["candidates"][0]
        self.assertEqual(first["name_score"], 91)
        self.assertFalse(first["tag_changed"])
        self.assertTrue(first["official"])

    def test_the_name_is_found_even_when_docker_search_finds_nothing(self):
        client = client_with(existing=["postgres:15"])
        result = imagesearch.find_alternatives(client, "postgress:15", no_tags)

        self.assertEqual(result["candidates"][0]["image"], "postgres:15")

    def test_a_wrong_tag_gets_the_nearest_real_tag_and_the_next_one(self):
        client = client_with(existing=["nginx", "nginx:1.25.5", "nginx:1.25.3"])
        tags = lambda repo, hint="": ["1.25.5", "1.25.3", "latest"]  # noqa: E731
        result = imagesearch.find_alternatives(client, "nginx:1.25.99", tags)

        self.assertEqual([item["image"] for item in result["candidates"]], ["nginx:1.25.5", "nginx:1.25.3"])
        self.assertTrue(result["candidates"][0]["tag_changed"])
        self.assertFalse(result["candidates"][0]["major_change"])

    def test_a_tag_that_does_not_exist_anywhere_falls_back_to_the_default_tag_with_a_note(self):
        client = client_with(existing=["nginx:latest"])
        result = imagesearch.find_alternatives(client, "nginx:zzzzzz", no_tags)

        self.assertEqual(result["candidates"][0]["image"], "nginx:latest")
        self.assertIn("default tag", result["candidates"][0]["tag_note"])

    def test_a_stranger_with_the_same_name_is_not_offered_for_an_official_image(self):
        client = client_with(existing=["nginx:1.25", "rv98/nginxx:1.25"],
                             search_results=[hub("nginx"), hub("rv98/nginxx", official=False, stars=0)])
        result = imagesearch.find_alternatives(client, "nginxx:1.25", no_tags)

        self.assertEqual([item["image"] for item in result["candidates"]], ["nginx:1.25"])

    def test_the_tag_lookup_gets_a_hint_with_the_wanted_version(self):
        client = client_with(existing=["nginx", "nginx:1.25.5"])
        hints = []

        def tags(repo, hint=""):
            hints.append(hint)
            return ["1.25.5"]

        imagesearch.find_alternatives(client, "nginx:1.25.99", tags)
        self.assertEqual(hints[0], "1.25")

    def test_a_name_nothing_is_near_gives_none(self):
        result = imagesearch.find_alternatives(client_with(existing=["nginx"]), "zzzqqq:1", no_tags)
        self.assertEqual(result["status"], "none")
        self.assertEqual(result["candidates"], [])

    def test_images_that_do_not_exist_are_never_offered(self):
        # "redis" is a close name but the registry does not have it: only "rediss"-like real ones count
        result = imagesearch.find_alternatives(client_with(existing=[]), "redis:7", no_tags)
        self.assertEqual(result["candidates"], [])

    def test_no_network_is_reported_as_offline_and_nothing_is_guessed(self):
        result = imagesearch.find_alternatives(client_with(existing=["nginx"], down=True), "nginxx", no_tags)
        self.assertEqual(result["status"], "offline")
        self.assertEqual(result["candidates"], [])

    def test_another_registry_is_not_searched(self):
        client = client_with(existing=[])
        result = imagesearch.find_alternatives(client, "ghcr.io/me/app:1", no_tags)
        self.assertEqual(result["status"], "other_registry")
        self.assertEqual(client.images.searched, [])


class ListTagsTests(unittest.TestCase):

    def opener(self, pages):
        pages = list(pages)

        def open_url(request, timeout=None):
            body = json.dumps(pages.pop(0)).encode()
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = body
            return response
        return open_url

    def test_reads_the_tags_of_an_official_image(self):
        seen = []
        opener = self.opener([{"results": [{"name": "1.25"}, {"name": "latest"}], "next": None}])

        def spy(request, timeout=None):
            seen.append(request.full_url)
            return opener(request, timeout)

        self.assertEqual(imagesearch.list_tags("nginx", opener=spy), ["1.25", "latest"])
        self.assertIn("/repositories/library/nginx/tags", seen[0])
        self.assertNotIn("name=", seen[0])

    def test_a_hint_asks_for_the_neighbourhood_of_the_tag(self):
        seen = []
        opener = self.opener([{"results": [{"name": "1.25.5"}], "next": None}])

        def spy(request, timeout=None):
            seen.append(request.full_url)
            return opener(request, timeout)

        self.assertEqual(imagesearch.list_tags("nginx", "1.25", opener=spy), ["1.25.5"])
        self.assertTrue(seen[0].endswith("&name=1.25"))

    def test_follows_the_next_page(self):
        opener = self.opener([{"results": [{"name": "a"}], "next": "x"}, {"results": [{"name": "b"}], "next": None}])
        self.assertEqual(imagesearch.list_tags("me/app", opener=opener), ["a", "b"])

    def test_a_network_error_gives_no_tags(self):
        def broken(request, timeout=None):
            raise OSError("down")
        self.assertEqual(imagesearch.list_tags("nginx", opener=broken), [])


class SandboxTests(unittest.TestCase):

    ATTRS = {"Name": "/web", "Image": "sha256:a", "Config": {"Env": ["DB_PASSWORD=x"], "Cmd": ["run"]},
             "HostConfig": {"PortBindings": {"80/tcp": [{"HostPort": "8080"}]}}, "Mounts": []}

    def test_a_stranger_image_gets_no_network_and_limits(self):
        settings = imagesearch.sandbox_settings(self.ATTRS, official=False)
        self.assertEqual(settings["network_mode"], "none")
        self.assertEqual(settings["mem_limit"], imagesearch.TEST_MEMORY)
        self.assertEqual(settings["security_opt"], ["no-new-privileges"])
        self.assertIn("pids_limit", settings)

    def test_an_official_image_gets_a_network(self):
        settings = imagesearch.sandbox_settings(self.ATTRS, official=True)
        self.assertNotIn("network_mode", settings)

    def test_ports_and_volumes_are_never_copied(self):
        settings = imagesearch.sandbox_settings(self.ATTRS, official=True)
        for key in ("ports", "volumes", "binds", "restart_policy"):
            self.assertNotIn(key, settings)

    def test_a_smaller_memory_limit_of_the_container_is_kept(self):
        attrs = dict(self.ATTRS, HostConfig={"Memory": 100 * 1024 * 1024})
        self.assertEqual(imagesearch.sandbox_settings(attrs, True)["mem_limit"], 100 * 1024 * 1024)


class TestCandidateTests(unittest.TestCase):

    ATTRS = SandboxTests.ATTRS

    def run_test(self, passed=True, pull_error=None):
        client = mock.Mock()
        if pull_error:
            client.images.pull.side_effect = pull_error
        with mock.patch.object(imagesearch.preflight, "run_candidate",
                               return_value={"passed": passed, "reason": "it kept running"}) as run:
            outcome = imagesearch.test_candidate(client, {"image": "nginx:1.25", "official": True}, self.ATTRS,
                                                 "web", lambda text: None)
        return client, run, outcome

    def test_a_passing_image_is_pulled_and_tested_in_the_sandbox(self):
        client, run, outcome = self.run_test()
        client.images.pull.assert_called_once_with("nginx:1.25")
        self.assertTrue(outcome["passed"])
        self.assertTrue(outcome["network"])
        self.assertEqual(run.call_args[0][1], "nginx:1.25")

    def test_a_failing_image_reports_why(self):
        _, _, outcome = self.run_test(passed=False)
        self.assertFalse(outcome["passed"])
        self.assertEqual(outcome["reason"], "it kept running")

    def test_an_image_that_cannot_be_pulled_is_not_started(self):
        _, run, outcome = self.run_test(pull_error=docker.errors.APIError("boom"))
        self.assertFalse(outcome["passed"])
        self.assertIn("could not be pulled", outcome["reason"])
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
