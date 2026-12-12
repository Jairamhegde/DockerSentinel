# DockerSentinel – Quick Demo (every diagnosis and recovery type)

Paste the commands in order. Every container is named `d-…`, so one cleanup line removes them all.
For the longer, step-by-step runbook (rollback, "failed again", crash threshold) see `docs/DEMO.md`.

## Setup (once)

```bash
cd "/run/media/jairam/New Volume/DockerSentinel"
source .venv/bin/activate
docker pull alpine                      # so nothing is downloaded during the demo
docker rm -f $(docker ps -aq --filter name=d-) 2>/dev/null
```

**Terminal 1** – start Sentinel BEFORE creating any container, leave it running:
```bash
cd "/run/media/jairam/New Volume/DockerSentinel" && source .venv/bin/activate
sentinel watch                  # diagnose + auto-recover (needs Ansible)
# sentinel watch --no-recover   # diagnose only, never touches containers
```

**Terminal 2** – run the commands below.

---

## A. Sentinel FIXES it (automatic recovery)

### 1. Temporary glitch → `restart`
Fails once with "connection refused", works on the second start.
```bash
docker run -d --name d-restart alpine sh -c 'if [ ! -f /tmp/started ]; then touch /tmp/started; echo "db:5432 connect: connection refused"; exit 1; fi; echo "app running"; sleep 3600'
```
Expect: crashed → cause "could not reach another service" → Ansible `restart` → recovered after 15 s.

### 2. Out of memory → `raise_memory` (×1.5)
```bash
docker run -d --name d-memory --memory 32m --memory-swap 32m --shm-size 128m alpine sh -c 'rm -f /dev/shm/data; dd if=/dev/zero of=/dev/shm/data bs=1M count=40 2>/dev/null || exit 1; echo "loaded 40 MB"; sleep 3600'
docker inspect d-memory --format '{{.HostConfig.Memory}}'     # after recovery: 50331648 (48 MB)
```
Expect: "used more memory than allowed" → limit 32 MB → 48 MB → recovered.

### 3. Failing health check → `restart`
```bash
docker run -d --name d-health --health-cmd 'exit 1' --health-interval 5s --health-retries 2 alpine sleep 3600
```
Expect: "running, but its health check keeps failing" → restart.

### 4. Bad new build → `rollback` to the last good image
Needs a good version that ran 15 s under `watch`. Full steps: `docs/DEMO.md`, demos 3 and 4.
```bash
git checkout demo-app/Dockerfile
docker build -t demo-app -f demo-app/Dockerfile demo-app
docker run -d --name d-rollback demo-app
sleep 35                                                       # becomes the "good" version
sed -i 's/"sh", "app.sh"/"shh", "app.sh"/' demo-app/Dockerfile # break it
docker build -t demo-app -f demo-app/Dockerfile demo-app
docker rm -f d-rollback && docker run -d --name d-rollback demo-app   # Docker error is expected
git checkout demo-app/Dockerfile
```
Expect: "command does not exist" + "start command changed" → `rollback` → recovered.

---

## B. Sentinel DIAGNOSES it and calls a human (`give_up`, no blind restarts)

Each gives a plain-language cause, a fix and a command to run, plus a 🆘 alert.

### 5. Missing environment variable
```bash
docker run -d --name d-env alpine sh -c 'echo "Error: environment variable DATABASE_URL is not set"; exit 1'
```
Expect: "needs the environment variable DATABASE_URL". Only a fingerprint is stored, never the value.

### 6. Invalid environment variable
```bash
docker run -d --name d-envbad -e PORT=abc alpine sh -c 'echo "invalid value for environment variable PORT"; exit 1'
```

### 7. Wrong start command (exit 127)
```bash
docker run -d --name d-cmd alpine no-such-command
```
Expect: "command does not exist inside the image" + check CMD/ENTRYPOINT.

### 8. Script not executable (exit 126)
```bash
docker run -d --name d-exec alpine sh -c 'echo "#!/bin/sh" > /tmp/run.sh; /tmp/run.sh'
```
Expect: "exists but is not allowed to run" + `chmod +x`.

### 9. Port already in use
```bash
docker run -d --name d-port1 -p 8099:80 alpine sleep 3600
docker run -d --name d-port2 -p 8099:80 alpine sleep 3600     # Docker error is expected
```
Expect: "Port 8099 is already used by another container" + `docker ps --filter publish=8099`.

### 10. Missing file or folder
```bash
docker run -d --name d-file alpine sh -c 'cat /data/config.yml'
```
Expect: "looked for a file or folder that does not exist" (check COPY steps and `-v` mounts).

### 11. Permission denied
```bash
docker run -d --name d-perm alpine sh -c 'echo "PermissionError: [Errno 13] Permission denied: /data/app.db"; exit 1'
```

### 12. Missing library
```bash
docker run -d --name d-module alpine sh -c 'echo "ModuleNotFoundError: No module named flask"; exit 1'
```
Expect: "library the app needs is not installed" + rebuild the image.

### 13. Crash loop (restart count above 3)
```bash
docker run -d --name d-loop --restart always alpine sh -c 'exit 1'
```
Expect: "stuck in a crash loop … restarting will not fix it" + `docker update --restart=no d-loop`.

### 14. Keeps failing → tries, then escalates
```bash
docker run -d --name d-again alpine sh -c 'echo "api:8080 connect: connection refused"; exit 1'
```
Expect: restart → ⚠️ failed again → restart → 🆘 cannot be recovered ("Tried … times").

---

## C. Early warning only (container untouched)

### 15. Memory leak
```bash
docker run -d --name d-leak --memory 64m --memory-swap 64m --shm-size 128m alpine sh -c 'i=0; while [ $i -lt 28 ]; do dd if=/dev/zero of=/dev/shm/leak$i bs=1M count=2 2>/dev/null; i=$((i+1)); sleep 1; done; sleep 3600'
```
Expect: 🧠 "possible memory leak in d-leak" (about 1 min).

---

## Summary table

| # | Container | Diagnosis | Recovery |
|---|---|---|---|
| 1 | d-restart | cannot reach another service | `restart` |
| 2 | d-memory | out of memory | `raise_memory` |
| 3 | d-health | health check failing | `restart` |
| 4 | d-rollback | bad build / command changed | `rollback` |
| 5–6 | d-env, d-envbad | missing / invalid env variable | `give_up` |
| 7 | d-cmd | command not found (127) | `give_up` |
| 8 | d-exec | not executable (126) | `give_up` |
| 9 | d-port2 | port already allocated | `give_up` |
| 10–12 | d-file, d-perm, d-module | file missing / permission / library missing | `give_up` |
| 13 | d-loop | crash loop | `give_up` |
| 14 | d-again | repeated failure | restart ×N, then `give_up` |
| 15 | d-leak | memory leak | warning only |

**Not shown live:** `retry_pull` (registry unreachable or rate limit). A failed `docker run` never creates a
container, so there is nothing for Sentinel to watch. It is covered by the unit tests and by `python3 live_test.py`.

## Check results and clean up

```bash
sentinel history -n 20                                       # all saved tickets
docker rm -f $(docker ps -aq --filter name=d-) 2>/dev/null   # remove every demo container
git checkout demo-app/Dockerfile                             # restore the demo app
```
Press Ctrl+C in Terminal 1 to stop Sentinel.

**Backup if the live demo fails:** `sentinel demo` (a 10-second self-running demo).
**Fully automatic version:** `python3 live_test.py` (creates, breaks and checks everything, about 4 minutes).
