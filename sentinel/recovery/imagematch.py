"""
Works out what a wrong image name or tag ("nginxx", "node:20.99") probably meant. Text comparison only (no Docker,
no network); lookups are in imagesearch.py. The name and tag scores are separate. Under MIN_SCORE nothing is offered,
under LIKE_ENOUGH it is offered as "nearest, not the actual match", and at most MAX_CHOICES are shown.
"""

import difflib
import re


LIKE_ENOUGH = 70
MIN_SCORE = 50
MAX_CHOICES = 2

HUB_HOSTS = ("docker.io", "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com")

# Official Docker Hub images that are pulled very often. `docker search` only
# finds names that contain the search word, so a typo finds nothing; these are
# compared too. Every one is checked against the registry before it is offered.
POPULAR = (
    "nginx", "redis", "postgres", "mysql", "mariadb", "mongo", "node", "python", "httpd", "alpine",
    "ubuntu", "debian", "busybox", "golang", "php", "ruby", "rabbitmq", "memcached", "elasticsearch",
    "kibana", "logstash", "traefik", "haproxy", "caddy", "wordpress", "nextcloud", "ghost", "registry",
    "rust", "maven", "gradle", "influxdb", "telegraf", "vault", "consul", "couchdb", "cassandra",
    "neo4j", "zookeeper", "solr", "tomcat", "sonarqube", "mongo-express", "adminer", "phpmyadmin",
    "nats", "perl", "bash", "hello-world", "docker", "drupal", "joomla", "redmine", "odoo", "fedora",
    "archlinux", "amazonlinux", "almalinux", "rockylinux", "eclipse-temurin", "openjdk", "dotnet",
    "swift", "dart", "erlang", "elixir", "haskell", "julia", "r-base", "mongo", "percona", "kong",
    "varnish", "squid", "ubuntu", "clojure", "groovy", "jruby", "pypy", "flink", "storm", "spark",
)

_TAG = re.compile(r"^v?(\d+(?:\.\d+)*)(?:[-_.]?([A-Za-z].*))?$")
_REPEATED_LETTER = re.compile(r"(.)\1+")


def split_reference(reference):
    """
    Split an image name into {"registry" ("" for Docker Hub), "repo", "tag", "digest"}:
    "docker.io/library/nginx:1.25" gives repo "nginx" on Docker Hub.
    """
    text = (reference or "").strip()
    digest = ""
    if "@" in text:
        text, digest = text.split("@", 1)

    tag = ""
    if ":" in text.rsplit("/", 1)[-1]:
        text, tag = text.rsplit(":", 1)

    registry = ""
    first, _, rest = text.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        registry, text = first, rest
        if registry.lower() in HUB_HOSTS:
            registry = ""

    if registry == "" and text.startswith("library/"):
        text = text[len("library/"):]

    return {"registry": registry, "repo": text, "tag": tag, "digest": digest}


def same_reference(first, second):
    """True when two image names point to the same image ("nginx" equals "docker.io/library/nginx:latest")."""
    one, two = split_reference(first), split_reference(second)
    if one["repo"] == "" or two["repo"] == "":
        return False
    return ((one["registry"].lower(), one["repo"].lower(), one["tag"] or "latest", one["digest"]) ==
            (two["registry"].lower(), two["repo"].lower(), two["tag"] or "latest", two["digest"]))


def same_repository(first, second):
    """True when two image names are the same repository, whatever their tags (Docker's "pull access denied" leaves the tag out)."""
    one, two = split_reference(first), split_reference(second)
    if one["repo"] == "" or two["repo"] == "":
        return False
    return (one["registry"].lower(), one["repo"].lower()) == (two["registry"].lower(), two["repo"].lower())


def join_reference(repo, tag=""):
    """The image name again: "nginx" + "1.25" -> "nginx:1.25"."""
    return repo + (":" + tag if tag else "")


def score(wanted, found):
    """How alike two names are, 0 to 100 (case does not matter)."""
    first, second = (wanted or "").lower(), (found or "").lower()
    if first == "" or second == "":
        return 0
    return int(round(difflib.SequenceMatcher(None, first, second).ratio() * 100))


def search_terms(repo):
    """
    The words to give to `docker search`. A search only finds names that
    contain the word, so a typo ("nginxx") needs the shorter variants
    ("nginx", "ngin") to find anything.
    """
    base = repo.rsplit("/", 1)[-1].lower()
    terms = [repo.lower(), base, _REPEATED_LETTER.sub(r"\1", base), base[:-1], base[:4]]
    if "-" in base:
        terms.append(base.split("-")[0])

    unique = []
    for term in terms:
        if len(term) >= 3 and term not in unique:
            unique.append(term)
    return unique[:5]


def rank(wanted_repo, found):
    """
    The candidates for a wrong name, best first. `found` is the `docker search` results; the popular official images
    are added and those under MIN_SCORE dropped. Ties: official first, then stars. Each gets "name_score" and "name_note".
    """
    pool = {}
    for item in found:
        pool[item["name"].lower()] = dict(item)
    for name in POPULAR:
        pool.setdefault(name, {"name": name, "official": True, "stars": 0, "description": ""})

    # A name without a namespace ("nginxx") means an official image. The same name under
    # someone else's namespace ("someone/nginxx") is a different publisher, not a fix.
    if "/" not in wanted_repo:
        pool = {name: item for name, item in pool.items() if "/" not in name}

    ranked = []
    for item in pool.values():
        item["name_score"] = score(wanted_repo, item["name"])
        if item["name_score"] < MIN_SCORE:
            continue
        item["name_note"] = match_note(item["name_score"], "name")
        ranked.append(item)

    ranked.sort(key=lambda item: (-item["name_score"], not item.get("official"), -int(item.get("stars") or 0),
                                  item["name"]))
    return ranked


def pick(candidates):
    """
    The images to offer: at most MAX_CHOICES, best first. When the best one is
    a good match (LIKE_ENOUGH or more), weaker ones are left out, because an
    unrelated second image would only be noise.
    """
    if not candidates:
        return []
    best = candidates[0]["name_score"]
    if best >= LIKE_ENOUGH:
        candidates = [item for item in candidates if item["name_score"] >= LIKE_ENOUGH]
    return candidates[:MAX_CHOICES]


def match_note(percent, what):
    """The warning for a weak match, or "" when the match is good enough."""
    if percent >= LIKE_ENOUGH:
        return ""
    return "This is the nearest " + what + ", not the actual match."


def parse_tag(tag):
    """
    A version tag as ((1, 25, 3), "alpine"), or None for a word tag such as
    "latest". "v1.25.3-alpine" and "1.25.3-alpine" give the same result.
    """
    found = _TAG.match(tag or "")
    if found is None:
        return None
    return tuple(int(part) for part in found.group(1).split(".")), (found.group(2) or "").lower()


def padded(version, length=6):
    """A version with zeros added, so (1, 25) and (1, 25, 0) compare as equal."""
    return tuple(version) + (0,) * (length - len(version))


def version_key(version, wanted):
    """
    Sort key for a version tag against the wanted one: first the versions that
    share the most leading numbers (same major, then same minor), then the
    nearest one that is not newer, and only then newer ones.
    """
    have, want = padded(version), padded(wanted)
    shared = 0
    for first, second in zip(have, want):
        if first != second:
            break
        shared += 1
    if have <= want:
        return (-shared, 0, tuple(-number for number in have))
    return (-shared, 1, have)


def tag_hint(wanted):
    """
    The start of a wanted tag, used to ask the registry for the tags in its neighbourhood
    ("1.25.99" -> "1.25", "20.99" -> "20", "alpin" -> "alp"). The newest tags alone may
    not contain the old version the developer meant.
    """
    parsed = parse_tag(wanted)
    if parsed is None:
        return (wanted or "")[:3]
    numbers = parsed[0]
    return ".".join(str(number) for number in (numbers[:-1] or numbers))


def rank_tags(wanted, tags):
    """
    The existing `tags` nearest to the wanted tag as [(tag, score)], best first. A version ("1.25.99") is matched by its
    numbers and keeps its suffix ("-alpine"), because spelling alone prefers "1.25.9" to the real "1.25.5"; it always gets
    the nearest version. A word tag is matched by spelling, and words under MIN_SCORE are dropped.
    """
    unique = [tag for tag in dict.fromkeys(tags) if tag]
    parsed = parse_tag(wanted)
    ordered = []

    if parsed is not None:
        numbers, suffix = parsed
        same = []
        for tag in unique:
            other = parse_tag(tag)
            if other is not None and other[1] == suffix:
                same.append((version_key(other[0], numbers), tag))
        ordered = [tag for _, tag in sorted(same)]
        if ordered:
            return [(tag, score(wanted, tag)) for tag in ordered]

    ordered = sorted(unique, key=lambda tag: (-score(wanted, tag), tag))
    result = [(tag, score(wanted, tag)) for tag in ordered]
    return [(tag, percent) for tag, percent in result if percent >= MIN_SCORE]


def major_changes(wanted, found):
    """True when the found tag is a different major version than the wanted one."""
    first, second = parse_tag(wanted), parse_tag(found)
    return first is not None and second is not None and first[0][0] != second[0][0]
