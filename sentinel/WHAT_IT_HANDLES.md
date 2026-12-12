# What DockerSentinel handles

Sentinel watches your Docker containers. When something goes wrong it works out **why**, and then does one of two things:

- **Fixes it itself**, when the fix is safe and known.
- **Only tells you**, when a person has to decide. It never guesses.

Every failure, either way, becomes a **ticket** (cause, suggested fix, last logs) and an **alert** (Telegram, email, webhook).

## What it watches

| It notices | How |
|---|---|
| A container **crashed** (non-zero exit) | Docker events. Stops you made yourself (`docker stop`, exit code 0 or 143) are ignored. |
| A container **never started** | Checked every 5 seconds (for example a wrong command or a missing image). |
| A container is **unhealthy** | Its Docker health check keeps failing. |
| A container is in a **restart loop** | It keeps restarting. |
| A process inside was **killed for memory** | The container still looks "running", but part of the app is gone. |
| A container's memory is **steadily growing** | Memory is sampled every 30 s. This is a warning, before anything fails. |

## Fixed automatically

Only these four actions are ever taken, and only on the container that failed.

| Situation | What Sentinel does | Limit |
|---|---|---|
| It ran out of memory and **has a memory limit** | **Raises the limit** by 1.5x and restarts it | 2 times, then it looks like a leak and you are told |
| It ran out of memory and has **no limit** (the machine is short) | **Restarts** it | Once |
| A **new build broke it** (the image or a Dockerfile step changed since the last good run) | **Rolls back** to the last good image | Once |
| The image **could not be downloaded** for a temporary reason (registry unreachable, rate limit) | **Pulls it again** and starts it | 2 times |
| A **temporary problem**: a service it needs was not ready ("connection refused"), the health check failed, or nothing changed since it last worked | **Restarts** it | 2 times |
| It crashed and **Docker's restart policy** (`always`, `unless-stopped`, `on-failure`) already restarts it | **Nothing**, only watches whether that works | - |

"Last good run" means a version that ran healthy for 30 seconds (adjustable).

**Rollback keeps the failed container.** Instead of deleting it, Sentinel stops it and renames it `<name>-failed-<time>` (the newest 3 are kept), so you can still run `docker logs` or `docker cp` on it. It can never restart by itself, and Sentinel ignores it. If the rollback itself fails, the container is put back as it was. Containers managed by Docker Compose are not renamed.

## Only notifies: a person must fix it

Restarting or rolling back would not help, or Sentinel cannot know the right value. You get the cause and the suggested fix.

| Situation | Why Sentinel stops |
|---|---|
| A **setting changed** since it last worked: environment variable, port, volume, network, CPU limit | Only you know the right value |
| An environment variable is **missing or invalid** | It stays missing after a restart |
| The **start command is wrong** (command not found, exit code 127, not allowed to run, exit code 126) | The image itself is wrong |
| A **file or folder is missing** or not readable (`no such file`, `permission denied`) | A restart cannot create it |
| A **library is missing** (`ModuleNotFoundError`, `cannot find module`) | Needs a rebuild |
| The **port is already in use** | Another program owns it |
| **Wrong CPU type** (`exec format error`) or a **hard crash** (exit code 139) | The image does not suit this machine |
| The **image can never be pulled**: wrong name or tag, login required, no build for this CPU | Retrying gives the same answer |
| A container that **cannot start at all** (Docker refuses to create it) | Starting it again would fail the same way |
| It is in a **crash loop** (more than 3 restarts) | Restarting again will not help |
| It **still fails after the limits above**, or after 3 attempts in total | Further tries would only hide the problem |
| It crashes **more than 5 times within an hour** | Repairs pause; you are told at once |
| The container was **removed** (for example started with `--rm`) | Nothing left to repair |
| An **unknown** failure | Not a known pattern yet; the logs are shown |

After it gives up, further failures of the same container are not repeated for 30 minutes, so you are not flooded.

## Warning only

- **Possible memory leak**: memory grows steadily for several minutes and nears its limit (or grows 50% with no limit). Nothing is restarted. You get a heads-up to fix the app before it runs out.

## Test a new image before it replaces the running one

```bash
sentinel try-image myapp:2 --container myapp            # only test it
sentinel try-image myapp:2 --container myapp --replace  # replace myapp only if the test passes
```

Sentinel starts the new image as a separate copy and watches it for 30 s. The copy gets your container's settings (environment, command, user, memory) but **no ports and no volumes**, so it cannot disturb the running container or its data, and it is always removed afterwards. It fails if the image crashes, exits, restarts, runs out of memory or never becomes healthy, and it explains why in the same way as a ticket (for example "this image has no `python`", with the Dockerfile line to add). Exit code: 0 passed, 1 failed, 2 could not test. With `--replace`, the old container is kept as `<name>-previous-<time>`, and the command prints how to go back. A passing test shows that the image starts and stays up; it cannot prove the app works with your real data. The same check is on the interface's Pre-deploy check page, where a failed image shows why and how to fix it, and a passed one can replace the container after you confirm.

## Choosing which alerts are sent

In the interface's Settings ("Notify me about") you can switch off kinds of alert: container failed, failed again, recovered, manual fix needed, possible memory leak. A switched-off kind is sent on no channel (Telegram, email or webhook); the problem is still diagnosed, saved and shown in the interface. Recovery does not depend on this setting.

## Safety rules

- **Monitor-only mode** (`sentinel watch --no-recover`, or "Start (monitor only)" in the interface) never changes any container. It reports what it *would* have done.
- Each repair is **limited to 3 attempts** per incident, and repeated failures within 10 minutes count as the same incident.
- Sentinel never edits your Dockerfile or source code. It repairs the running container and tells you what to change.
- Secrets are never stored: environment values are saved only as SHA-256 fingerprints.
