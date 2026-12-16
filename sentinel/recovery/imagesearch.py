"""
Finds real images close to a name Docker could not pull, and tests them so the developer can choose with facts:
`docker search` with several spellings, rank by name score, check or replace the tag, then pull the best two and run
a sandbox test. Nothing here changes a file or a running container (that is sourcefix, on the developer's choice).
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import docker

from sentinel.recovery import imagematch, preflight


SEARCH_LIMIT = 25
CHECKED_NAMES = 4
LOOKUP_THREADS = 5
TAG_PAGES = 2
TAGS_URL = "https://hub.docker.com/v2/repositories/{path}/tags?page_size=100&ordering=last_updated&page={page}"
TAGS_TIMEOUT_SECONDS = 10
USER_AGENT = "docker-sentinel"

TEST_SECONDS = 10
TEST_MEMORY = 512 * 1024 * 1024
TEST_CPUS = 1.0
TEST_PIDS = 256


def search_hub(client, repo):
    """
    Runs `docker search` for every spelling of `repo`, all at the same time.
    Returns (results, reached): results are [{"name", "official", "stars", "description"}],
    reached is False when Docker Hub could not be asked at all (no network).
    """
    def ask(term):
        try:
            return client.images.search(term, limit=SEARCH_LIMIT)
        except Exception:
            return None

    terms = imagematch.search_terms(repo)
    with ThreadPoolExecutor(max_workers=LOOKUP_THREADS) as pool:
        answers = list(pool.map(ask, terms))

    results = {}
    for found in answers:
        for item in found or []:
            name = str(item.get("name") or "")
            if name:
                results[name.lower()] = {
                    "name": name,
                    "official": bool(item.get("is_official")),
                    "stars": int(item.get("star_count") or 0),
                    "description": str(item.get("description") or "")[:200],
                }
    return list(results.values()), any(found is not None for found in answers)


def image_exists(client, reference):
    """
    True when the registry has this image, False when it does not (or refuses
    to say), None when it could not be asked (no network). Nothing is downloaded.
    """
    try:
        client.images.get_registry_data(reference)
    except docker.errors.NotFound:
        return False
    except docker.errors.APIError as error:
        if getattr(error, "status_code", None) in (401, 403, 404):
            return False
        return None
    except Exception:
        return None
    return True


def list_tags(repo, hint="", opener=urllib.request.urlopen):
    """
    Tags of a Docker Hub repository (up to TAG_PAGES * 100), or [] when they cannot be read.
    With a `hint` only tags that contain it are listed ("1.25" finds 1.25.0 ... 1.25.5); without
    one, the newest. Only the repository name and the hint are sent. `opener` is replaced in tests.
    """
    path = repo if "/" in repo else "library/" + repo
    tags = []
    for page in range(1, TAG_PAGES + 1):
        url = TAGS_URL.format(path=urllib.parse.quote(path, safe="/"), page=page)
        if hint:
            url += "&name=" + urllib.parse.quote(hint, safe="")
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with opener(request, timeout=TAGS_TIMEOUT_SECONDS) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            break
        names = [str(item.get("name")) for item in data.get("results") or [] if item.get("name")]
        tags += names
        if not data.get("next"):
            break
    return tags


def entry(repo, tag, wanted_tag, note="", score=100):
    """One image to offer: the repository with a tag that exists, and what changed about the tag."""
    return {
        "image": imagematch.join_reference(repo, tag),
        "tag": tag,
        "tag_score": score,
        "tag_note": note or imagematch.match_note(score, "tag"),
        "tag_changed": tag != wanted_tag,
        "major_change": bool(tag) and bool(wanted_tag) and imagematch.major_changes(wanted_tag, tag),
    }


def resolve_tags(client, repo, wanted_tag, fetch_tags=list_tags):
    """
    The tags of `repo` to offer for the wanted tag, best first (at most two): the wanted tag if it exists, else the nearest
    existing tags, else the default tag with a note. Every tag was checked against the registry. [] = none found;
    None = the registry could not be asked, so nothing unchecked is offered.
    """
    exists = image_exists(client, imagematch.join_reference(repo, wanted_tag))
    if exists is True:
        return [entry(repo, wanted_tag, wanted_tag)]
    if exists is None:
        return None

    found = []
    if wanted_tag:
        near = fetch_tags(repo, imagematch.tag_hint(wanted_tag)) or fetch_tags(repo, "")
        for tag, percent in imagematch.rank_tags(wanted_tag, near):
            if image_exists(client, imagematch.join_reference(repo, tag)) is not False:
                found.append(entry(repo, tag, wanted_tag, score=percent))
            if len(found) == imagematch.MAX_CHOICES:
                break

    if not found and wanted_tag != "latest" and image_exists(client, repo + ":latest") is True:
        found.append(entry(repo, "latest", wanted_tag, "No tag is near '" + wanted_tag + "', so this is the "
                           "default tag. Check that it is the version you need.", 0))
    return found


def find_alternatives(client, reference, fetch_tags=list_tags):
    """
    Look for real images near the one that could not be pulled. Returns {"status", "wanted", "candidates"}; status is
    "found" (1 or 2 images), "none", "offline" or "other_registry". Each candidate has name, official, stars, scores,
    notes, image, tag, tag_changed and major_change.
    """
    parts = imagematch.split_reference(reference)
    result = {"status": "none", "wanted": reference, "candidates": []}
    if parts["registry"]:
        result["status"] = "other_registry"
        return result

    found, reached = search_hub(client, parts["repo"])
    ranked = imagematch.rank(parts["repo"], found)

    # Names that are only weak matches are not worth a registry check once good ones exist.
    to_check = [item for item in ranked if item["name_score"] >= imagematch.LIKE_ENOUGH] or ranked
    to_check = to_check[:CHECKED_NAMES]
    with ThreadPoolExecutor(max_workers=LOOKUP_THREADS) as pool:
        resolved = list(pool.map(lambda item: resolve_tags(client, item["name"], parts["tag"], fetch_tags), to_check))

    verified = []
    unreachable = 0
    for item, tags in zip(to_check, resolved):
        if tags is None:
            unreachable += 1
        elif tags:
            verified.append((item, tags))

    chosen = imagematch.pick([item for item, _ in verified])
    tags_of = {item["name"]: tags for item, tags in verified}

    for item in chosen:
        candidate = dict(item)
        candidate.update(tags_of[item["name"]][0])
        result["candidates"].append(candidate)

    # One good repository, but its tag had to change: offer the next nearest tag as the second choice.
    if len(chosen) == 1 and len(tags_of[chosen[0]["name"]]) > 1 and tags_of[chosen[0]["name"]][0]["tag_changed"]:
        second = dict(chosen[0])
        second.update(tags_of[chosen[0]["name"]][1])
        result["candidates"].append(second)

    if result["candidates"]:
        result["status"] = "found"
    elif unreachable > 0 or not reached:
        result["status"] = "offline"
    return result


def sandbox_settings(attrs, official):
    """
    Settings for the test copy of an image the developer has never run: the container's own command and environment
    (no ports, volumes or restart policy), limited memory, one CPU, few processes, no new privileges. Only official images
    get a network; anything else is a stranger's code that would also receive the environment, so it gets none.
    """
    try:
        settings = preflight.candidate_settings(attrs, {})
    except Exception:
        settings = {}

    settings.pop("network", None)
    if not official:
        settings["network_mode"] = "none"

    limit = settings.get("mem_limit") or TEST_MEMORY
    settings["mem_limit"] = min(int(limit), TEST_MEMORY)
    settings["nano_cpus"] = int(TEST_CPUS * 1e9)
    settings["pids_limit"] = TEST_PIDS
    settings["security_opt"] = ["no-new-privileges"]
    return settings


def test_candidate(client, candidate, attrs, name, printer=print):
    """
    Pull the image and start a short sandbox test copy. Returns {"passed", "reason", "network"}: it only says the image
    started and kept running (or exited 0), not that the app works with it. The copy is removed; the image stays.
    """
    reference = candidate["image"]
    official = bool(candidate.get("official"))
    outcome = {"passed": False, "reason": "", "network": official}

    printer("[recovery] pulling " + reference + " to test it ...")
    try:
        client.images.pull(reference)
    except Exception as error:
        outcome["reason"] = "it could not be pulled (" + type(error).__name__ + ")"
        return outcome

    settings = sandbox_settings(attrs, official)
    printer("[recovery] testing " + reference + " in a sandbox (" + ("with" if official else "without") + " network)")
    test = preflight.run_candidate(client, reference, settings, TEST_SECONDS, one_shot=True, base=name)
    outcome["passed"] = bool(test["passed"])
    outcome["reason"] = test["reason"]
    return outcome
