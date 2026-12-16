"""
Checks the image names in a project's Dockerfile (FROM) and compose files (image:) before building, and finds the
nearest real images for a missing one. Used by `sentinel check-source`, `sentinel build` and the interface. Nothing is
changed here; a line changes only through sourcefix.change_image_line when the developer chooses.
"""

import re
from concurrent.futures import ThreadPoolExecutor

import docker

from sentinel.recovery import imagematch, imagesearch, sourcefix


CHECK_THREADS = 5

# Words in a failed `docker build` that say an image could not be found or pulled.
MISSING_IMAGE_WORDS = (
    "failed to resolve source metadata",
    "pull access denied",
    "repository does not exist",
    "manifest unknown",
    "manifest for",
    "no such image",
)

# `docker build` options that are followed by a value (the value is not the folder).
VALUE_OPTIONS = {
    "-f", "--file", "-t", "--tag", "--build-arg", "--target", "--platform", "--label", "--network",
    "--progress", "--secret", "--ssh", "--cache-from", "--cache-to", "-o", "--output", "--add-host",
    "--cgroup-parent", "--cpu-period", "--cpu-quota", "-c", "--cpu-shares", "--cpuset-cpus",
    "--cpuset-mems", "--iidfile", "--isolation", "-m", "--memory", "--memory-swap", "--shm-size",
    "--ulimit", "--builder", "--annotation", "--attest", "--allow", "--call", "--check", "--metadata-file",
    "--provenance", "--sbom", "--build-context",
}


def looks_like_missing_image(text):
    """True when the output of a failed build says an image could not be found or pulled."""
    lowered = (text or "").lower()
    return any(word in lowered for word in MISSING_IMAGE_WORDS)


def parse_build_arguments(arguments):
    """
    The folder and the Dockerfile name of a `docker build` command line.
    Returns (folder, dockerfile) where dockerfile is "" for the default one. A "-f"
    pointing into another folder is not understood (folder is then "").
    """
    folder = ""
    dockerfile = ""
    skip = False
    for position, word in enumerate(arguments):
        if skip:
            skip = False
            continue
        if word in ("-f", "--file"):
            dockerfile = arguments[position + 1] if position + 1 < len(arguments) else ""
            skip = True
        elif word.startswith("--file="):
            dockerfile = word.split("=", 1)[1]
        elif word in VALUE_OPTIONS:
            skip = True
        elif word.startswith("-"):
            continue
        else:
            folder = word
    return folder or ".", dockerfile


def indent_of(line):
    """How many characters of space start the line."""
    return len(line) - len(line.lstrip())


def has_build_key(lines, number):
    """
    True when the compose service that holds line `number` also has a "build:" key. Its
    image name is then the name of the image to build, not one to pull.
    """
    indent = indent_of(lines[number])
    start = number - 1
    while start >= 0:
        line = lines[start]
        if line.strip() and not line.lstrip().startswith("#") and indent_of(line) < indent:
            break
        start -= 1
    if start < 0:
        return False

    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if indent_of(line) <= indent_of(lines[start]):
            break
        if indent_of(line) == indent and line.lstrip().startswith("build:"):
            return True
    return False


def find_images(folder):
    """
    The image names a project's files pull: [{"file", "line", "image", "kind", "hash"}]. Skipped: scratch, variables
    ("${BASE}"), earlier build stages, and compose images the same service builds itself.
    """
    found = []
    for name in sourcefix.source_files(folder):
        text = sourcefix.read_file(folder, name)
        lines = text.splitlines()
        dockerfile = name == sourcefix.DOCKERFILE
        stages = set()

        for number, line in enumerate(lines):
            if dockerfile:
                match = sourcefix._FROM_LINE.match(line)
                if match is None:
                    continue
                image = match.group(2)
                stage = re.search(r"\s+AS\s+(\S+)", match.group(3), re.IGNORECASE)
                skip = image.lower() in stages or image.lower() == "scratch"
                if stage:
                    stages.add(stage.group(1).lower())
            else:
                match = sourcefix._IMAGE_LINE.match(line)
                if match is None:
                    continue
                image = match.group(3)
                skip = has_build_key(lines, number)

            if skip or "$" in image:
                continue
            found.append({"file": name, "line": number + 1, "image": image,
                          "kind": "FROM" if dockerfile else "image", "hash": sourcefix.fingerprint(text)})
    return found


def image_status(client, image):
    """
    "local" when the image is on this machine, "ok" when the registry has it, "missing"
    when it does not (or refuses to say), "unknown" when the registry could not be asked.
    """
    try:
        client.images.get(image)
        return "local"
    except docker.errors.ImageNotFound:
        pass
    except Exception:
        return "unknown"

    exists = imagesearch.image_exists(client, image)
    return "unknown" if exists is None else ("ok" if exists else "missing")


def check_images(client, references, test=True, printer=lambda text: None, find=imagesearch.find_alternatives):
    """
    Check every distinct image of `references` (from find_images). Each result has "image", "status" (local | ok |
    missing | unknown), "where", "search" and "candidates". For a missing Docker Hub image the candidates are the nearest
    real ones, sandbox-tested when test=True.
    """
    grouped = {}
    for reference in references:
        grouped.setdefault(reference["image"], []).append(reference)

    names = list(grouped)
    with ThreadPoolExecutor(max_workers=CHECK_THREADS) as pool:
        statuses = list(pool.map(lambda image: image_status(client, image), names))

    results = []
    for image, status in zip(names, statuses):
        item = {
            "image": image, "status": status, "search": "", "candidates": [],
            "where": [{key: ref[key] for key in ("file", "line", "hash", "kind")} for ref in grouped[image]],
        }
        if status == "missing":
            printer("[check] " + image + " does not exist, looking for similar images ...")
            found = find(client, image)
            item["search"] = found["status"]
            item["candidates"] = found["candidates"]
            if test:
                for candidate in item["candidates"]:
                    candidate["test"] = imagesearch.test_candidate(client, candidate, {}, "source-check", printer)
        results.append(item)
    return results


def missing_images(results):
    """The entries of check_images whose image does not exist."""
    return [item for item in results if item["status"] == "missing"]


def describe(results):
    """
    The result as lines of text for the terminal: what is missing, the nearest images with
    their scores and test results, and the notes about weak matches. Pure text, no Docker.
    """
    lines = []
    for item in results:
        places = ", ".join(place["file"] + " line " + str(place["line"]) for place in item["where"])
        if item["status"] == "unknown":
            lines.append("? " + item["image"] + " (" + places + "): could not be checked (no network?).")
            continue
        if item["status"] != "missing":
            continue

        lines.append("x " + item["image"] + " (" + places + "): this image does not exist.")
        if item["candidates"]:
            lines.append("  Nearest real images:")
        for number, candidate in enumerate(item["candidates"], 1):
            text = "  " + str(number) + ". " + candidate["image"] + "  (name match " + str(candidate["name_score"]) + "%, "
            text += "official Docker image" if candidate.get("official") else str(candidate.get("stars", 0)) + " stars"
            if candidate.get("tag_changed"):
                text += ", tag changed: " + str(candidate["tag_score"]) + "% match"
            lines.append(text + ")")
            for note in (candidate.get("name_note"), candidate.get("tag_note")):
                if note:
                    lines.append("     " + note)
            if candidate.get("major_change"):
                lines.append("     This is a different major version. Check that your app supports it.")
            test = candidate.get("test")
            if test:
                lines.append("     Test: " + ("started and stayed up" if test["passed"] else "did not pass (" + test["reason"] + ")") +
                             ("; with network" if test.get("network") else "; without network"))
        if not item["candidates"]:
            lines.append("  " + {
                "offline": "Docker Hub could not be reached, so nothing could be compared.",
                "other_registry": "This image is on another registry, which Sentinel cannot search. Check the name and your login.",
            }.get(item["search"], "No image on Docker Hub is close to that name. Use another image."))
    return lines


def apply_choice(folder, item, chosen):
    """
    Replace the missing image of `item` by `chosen` (one of its candidates) on every line that names it; each file is
    read again just before the change. Returns the backup paths. Raises sourcefix.SourceError.
    """
    if chosen not in [candidate["image"] for candidate in item["candidates"]]:
        raise sourcefix.SourceError("Choose one of the suggested images.")

    backups = []
    for place in item["where"]:
        fresh = sourcefix.fingerprint(sourcefix.read_file(folder, place["file"]))
        backups.append(sourcefix.change_image_line(folder, place["file"], fresh, item["image"], chosen, place["line"]))
    return backups
