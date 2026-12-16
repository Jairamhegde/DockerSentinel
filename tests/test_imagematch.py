import isolate  # noqa: F401  (must come first: temporary database)
"""
Tests for matching a wrong image name or tag to real ones. Pure logic: no Docker, no network.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel.recovery import imagematch as match  # noqa: E402


def found(name, official=False, stars=0):
    return {"name": name, "official": official, "stars": stars, "description": ""}


class SplitReferenceTests(unittest.TestCase):

    def test_plain_name_and_tag(self):
        parts = match.split_reference("nginxx:1.25")
        self.assertEqual((parts["registry"], parts["repo"], parts["tag"]), ("", "nginxx", "1.25"))

    def test_docker_hub_spellings_are_the_same_repo(self):
        for text in ("nginx", "library/nginx", "docker.io/library/nginx", "index.docker.io/library/nginx"):
            parts = match.split_reference(text)
            self.assertEqual((parts["registry"], parts["repo"]), ("", "nginx"), text)

    def test_other_registries_are_recognised(self):
        self.assertEqual(match.split_reference("ghcr.io/me/app:1")["registry"], "ghcr.io")
        # the colon after localhost is a port, not a tag
        parts = match.split_reference("localhost:5000/app")
        self.assertEqual((parts["registry"], parts["repo"], parts["tag"]), ("localhost:5000", "app", ""))

    def test_a_digest_is_kept_apart(self):
        self.assertEqual(match.split_reference("nginx@sha256:abc")["digest"], "sha256:abc")

    def test_same_reference(self):
        self.assertTrue(match.same_reference("nginx", "docker.io/library/nginx:latest"))
        self.assertFalse(match.same_reference("nginx:1.25", "nginx:1.26"))
        self.assertFalse(match.same_reference("", ""))


    def test_same_repository_ignores_the_tag(self):
        self.assertTrue(match.same_repository("nginxx", "nginxx:1.25"))
        self.assertTrue(match.same_repository("docker.io/library/nginx:1", "nginx:2"))
        self.assertFalse(match.same_repository("nginx", "ghcr.io/nginx"))


class NameMatchTests(unittest.TestCase):

    def best(self, wrong, results=()):
        ranked = match.rank(wrong, list(results))
        return [(item["name"], item["name_score"]) for item in ranked]

    def test_a_doubled_letter_finds_the_real_name(self):
        ranked = self.best("nginxx")
        self.assertEqual(ranked[0], ("nginx", 91))

    def test_other_typos(self):
        self.assertEqual(self.best("postgress")[0][0], "postgres")
        self.assertEqual(self.best("rediss")[0][0], "redis")
        self.assertEqual(self.best("pyhton")[0][0], "python")

    def test_nothing_near_gives_nothing(self):
        self.assertEqual(self.best("zzzqqq"), [])

    def test_search_results_are_ranked_with_official_images_first_on_a_tie(self):
        ranked = match.rank("myapp", [found("someone/myapp", stars=5), found("myapp", official=True)])
        self.assertEqual(ranked[0]["name"], "myapp")

    def test_scores_below_the_limit_carry_the_nearest_note(self):
        item = match.rank("nginxx", [found("nginxc")])[0]
        self.assertEqual(item["name_note"], "")
        weak = match.rank("abcdefgh", [found("abcdwxyz")])
        self.assertEqual(weak[0]["name_score"], 50)
        self.assertIn("nearest name, not the actual match", weak[0]["name_note"])

    def test_a_name_without_a_namespace_only_gets_official_images(self):
        ranked = match.rank("nginxx", [found("rv98/nginxx"), found("nginx", official=True)])
        self.assertEqual([item["name"] for item in ranked][:1], ["nginx"])
        self.assertTrue(all("/" not in item["name"] for item in ranked))

    def test_a_name_with_a_namespace_may_get_namespaced_images(self):
        ranked = match.rank("bitnami/nginxx", [found("bitnami/nginx")])
        self.assertEqual(ranked[0]["name"], "bitnami/nginx")

    def test_search_terms_cover_a_typo(self):
        terms = match.search_terms("nginxx")
        self.assertIn("nginx", terms)
        self.assertLessEqual(len(terms), 5)
        self.assertEqual(len(terms), len(set(terms)))

    def test_a_good_best_match_hides_weak_ones(self):
        ranked = match.rank("postgress", [])
        self.assertEqual([item["name"] for item in match.pick(ranked)], ["postgres"])

    def test_a_weak_best_match_still_offers_two(self):
        ranked = [{"name": "aaaa", "name_score": 60}, {"name": "bbbb", "name_score": 55},
                  {"name": "cccc", "name_score": 52}]
        self.assertEqual([item["name"] for item in match.pick(ranked)], ["aaaa", "bbbb"])

    def test_nothing_to_pick(self):
        self.assertEqual(match.pick([]), [])


class TagMatchTests(unittest.TestCase):

    TAGS = ["latest", "1.27.0", "1.25.5", "1.25.3", "1.25.5-alpine", "1.24.0", "2.0"]

    def test_nearest_version_is_kept_in_the_same_major_and_minor(self):
        self.assertEqual(match.rank_tags("1.25.99", self.TAGS)[0][0], "1.25.5")

    def test_the_suffix_is_kept(self):
        tags = ["20.5-alpine", "20.5", "18.1-alpine"]
        self.assertEqual(match.rank_tags("20.99-alpine", tags)[0][0], "20.5-alpine")

    def test_a_word_tag_is_matched_by_spelling(self):
        self.assertEqual(match.rank_tags("alpin", ["alpine", "slim", "latest"])[0][0], "alpine")

    def test_unrelated_word_tags_are_not_offered(self):
        self.assertEqual(match.rank_tags("zzzzzz", ["alpine", "slim"]), [])

    def test_a_version_always_gets_the_nearest_existing_one(self):
        ranked = match.rank_tags("20.99", ["18.1", "16.0"])
        self.assertEqual(ranked[0][0], "18.1")
        self.assertLess(ranked[0][1], match.LIKE_ENOUGH)

    def test_major_change_is_detected(self):
        self.assertTrue(match.major_changes("20.99", "18.1"))
        self.assertFalse(match.major_changes("1.25.99", "1.25.5"))
        self.assertFalse(match.major_changes("alpin", "alpine"))

    def test_the_hint_is_the_start_of_the_wanted_tag(self):
        self.assertEqual(match.tag_hint("1.25.99"), "1.25")
        self.assertEqual(match.tag_hint("20.99"), "20")
        self.assertEqual(match.tag_hint("3"), "3")
        self.assertEqual(match.tag_hint("alpin"), "alp")

    def test_version_parsing(self):
        self.assertEqual(match.parse_tag("v1.25.3-alpine"), ((1, 25, 3), "alpine"))
        self.assertIsNone(match.parse_tag("latest"))


if __name__ == "__main__":
    unittest.main()
