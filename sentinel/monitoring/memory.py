"""
Memory leak detection: warns BEFORE a growing container is killed. It looks like a leak when, over the last
WINDOW samples, memory rose in almost every one, grew by MIN_GROWTH (20%) and is near its limit (70%) or, with no
limit, grew by 50%. At most one warning per COOLDOWN per container; SENTINEL_MEMORY_INTERVAL sets the interval.
"""

import os
import time
from collections import deque
from datetime import datetime, timedelta

from sentinel.monitoring import naming


WINDOW = 10
RISING_SHARE = 0.8
MIN_GROWTH = 0.20
NEAR_LIMIT = 0.70
NO_LIMIT_GROWTH = 0.50
COOLDOWN = timedelta(minutes=30)
DEFAULT_INTERVAL = 30


def get_interval():
    value = os.environ.get("SENTINEL_MEMORY_INTERVAL", "")
    try:
        seconds = float(value)
    except ValueError:
        return DEFAULT_INTERVAL
    return max(seconds, 1.0)


def format_mb(number):
    return str(round(number / (1024 * 1024))) + " MB"


def working_set(stats):
    """
    Memory really in use, the same number `docker stats` shows:
    total usage minus file cache the kernel can drop at any time.
    Returns (used_bytes, limit_bytes), or None if stats are missing.
    """
    memory = stats.get("memory_stats") or {}
    usage = memory.get("usage")
    limit = memory.get("limit")
    if usage is None or limit is None:
        return None

    details = memory.get("stats") or {}
    cache = details.get("inactive_file", details.get("total_inactive_file", 0))
    if cache < usage:
        usage = usage - cache

    return usage, limit


def check_leak(samples, limit, has_limit):
    """
    Pure logic: decide if a list of memory samples (bytes, oldest first)
    looks like a leak. Returns a description string, or None.
    """
    if len(samples) < WINDOW:
        return None

    recent = list(samples)[-WINDOW:]
    first = recent[0]
    last = recent[-1]
    if first <= 0:
        return None

    rising = 0
    for i in range(1, len(recent)):
        if recent[i] > recent[i - 1]:
            rising = rising + 1

    if rising < RISING_SHARE * (len(recent) - 1):
        return None

    growth = (last - first) / first
    if growth < MIN_GROWTH:
        return None

    if has_limit:
        share = last / limit
        if share < NEAR_LIMIT:
            return None
        return ("Memory keeps growing: " + format_mb(first) + " -> " + format_mb(last) +
                " (+" + str(round(growth * 100)) + "%), now " + str(round(share * 100)) +
                "% of its " + format_mb(limit) + " limit.")

    if growth < NO_LIMIT_GROWTH:
        return None
    return ("Memory keeps growing: " + format_mb(first) + " -> " + format_mb(last) +
            " (+" + str(round(growth * 100)) + "%) and the container has no memory limit.")


class LeakWatcher:
    """
    Keeps the recent memory samples of every running container.
    """

    def __init__(self):
        self.samples = {}
        self.last_warning = {}

    def add_sample(self, container_id, used, limit, has_limit, now=None):
        """
        Record one sample. Returns a leak description when a NEW warning
        should be sent, otherwise None.
        """
        if now is None:
            now = datetime.now()

        history = self.samples.get(container_id)
        if history is None:
            history = deque(maxlen=WINDOW)
            self.samples[container_id] = history
        history.append(used)

        description = check_leak(history, limit, has_limit)
        if description is None:
            return None

        warned_at = self.last_warning.get(container_id)
        if warned_at is not None and now - warned_at < COOLDOWN:
            return None

        self.last_warning[container_id] = now
        return description

    def forget_missing(self, running_ids):
        for container_id in list(self.samples):
            if container_id not in running_ids:
                del self.samples[container_id]


def watch_memory(on_leak, stop=None, *, client=None):
    """
    Runs in its own thread, with its own Docker connection (unless `client` is
    supplied), until `stop` (a threading.Event) is set - or forever when it is None.
    on_leak(container, description) is called for every new warning.
    """
    import docker

    if client is None:
        client = docker.from_env()
    watcher = LeakWatcher()

    while stop is None or not stop.is_set():
        running_ids = set()

        for container in client.containers.list():
            if naming.is_sentinel_made(container.name):
                continue
            running_ids.add(container.id)
            try:
                stats = client.api.stats(container.id, stream=False, one_shot=True)
            except docker.errors.APIError:
                continue

            numbers = working_set(stats)
            if numbers is None:
                continue

            used, limit = numbers
            has_limit = container.attrs["HostConfig"]["Memory"] > 0
            description = watcher.add_sample(container.id, used, limit, has_limit)
            if description is not None:
                on_leak(container, description)

        watcher.forget_missing(running_ids)
        if stop is None:
            time.sleep(get_interval())
        else:
            stop.wait(get_interval())
