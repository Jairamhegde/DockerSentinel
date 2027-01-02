# DockerSentinel – Quick Demo (every diagnosis and recovery type)

Every demo has the same three parts: the **Dockerfile** (kept in `demos/<number>-<name>/`), the **command** that builds
and runs it, and what to **expect**. Every container and image is named `d-…`, so one cleanup line removes them all.
For the longer runbook (rollback, "failed again", crash threshold) see `docs/DEMO.md`.

## Setup (once)

```bash
cd "/run/media/jairam/New Volume/DockerSentinel"
source .venv/bin/activate
docker pull alpine && docker pull python:3.13.0-alpine    # so nothing is downloaded during the demo
docker rm -f $(docker ps -aq --filter name=d-) 2>/dev/null
```

**Terminal 1** – start Sentinel BEFORE creating any container, leave it running:
```bash
cd "/run/media/jairam/New Volume/DockerSentinel" && source .venv/bin/activate
sentinel watch                  # diagnose + auto-recover (needs Ansible)
# sentinel watch --no-recover   # diagnose only, never touches containers
```

**Terminal 2** – run the demos below (parts A to C need Sentinel watching, part D does not).

---

## A. Sentinel FIXES it (automatic recovery)

### 1. Temporary glitch → `restart`
Fails once with "connection refused", works on the second start (the marker file survives a restart).

`demos/01-restart/Dockerfile`
```dockerfile
FROM alpine
CMD if [ ! -f /tmp/started ]; then touch /tmp/started; echo "db:5432 connect: connection refused"; exit 1; fi; echo "app running"; sleep 3600
```
```bash
docker build -t d-restart demos/01-restart
docker run -d --name d-restart d-restart
```
Expect: crashed → cause "could not reach another service" → Ansible `restart` → recovered after 15 s.


## blind restart stoped and reported
```FROM alpine:latest

WORKDIR /app

COPY . .

CMD ["sh", "-c", "echo 'Application starting...' && sleep 10 && echo 'ERROR: Database connection failed!' && exit 1"]```


### fix

```FROM alpine:latest

WORKDIR /app

COPY . .

CMD ["sh", "-c", "echo 'Application starting...' && echo 'Database connection successful!' && sleep infinity"]
```

### 2. Out of memory → `raise_memory` (×1.5)
The app needs 40 MB, the container is limited to 32 MB.

`demos/02-memory/Dockerfile`
```dockerfile
FROM python:3.13.0-alpine

WORKDIR /app
CMD ["python","-c","x = bytearray(1024*1024*200);import time;time.sleep(60)"]
```
```bash
docker build -t demo .
docker run --name demo-cont --memory=50m demo-app
```


### 3. Failing health check → `restart`
The health check always fails.

`demos/03-health/Dockerfile`
```dockerfile
FROM alpine
HEALTHCHECK --interval=5s --retries=2 CMD exit 1
CMD ["sleep", "3600"]
```
```bash
docker build -t d-health demos/03-health
docker run -d --name d-health d-health
```
Expect: "running, but its health check keeps failing" → restart.

### 4. Bad new build → `rollback` to the last good image
Two versions of the same image: the good one runs, then a build with a misspelled start command replaces it.
Your own `demo-app/` is not touched.

`demos/04-rollback/Dockerfile.good` (the version that works)
```dockerfile
FROM alpine
WORKDIR /app
COPY app.sh config.txt ./
CMD ["sh", "app.sh"]

```
`demos/04-rollback/Dockerfile.bad` (`sh` is misspelled as `shh`)
```dockerfile
FROM alpine
WORKDIR /app
COPY app.sh config.txt ./
CMD ["shh", "app.sh"]

```

```bash
docker build -f demos/04-rollback/Dockerfile.good -t d-rollback:good demos/04-rollback

docker build -f demos/04-rollback/Dockerfile.bad -t d-rollback:bad demos/04-rollback
```


## B. Sentinel DIAGNOSES it and calls a human (`give_up`, no blind restarts)

Each gives a plain-language cause, a fix and a command to run, plus a 🆘 alert.

### 5. Missing environment variable
The app refuses to start without `DATABASE_URL`, which is never given.

`demos/05-env/Dockerfile`
```dockerfile
FROM alpine
CMD if [ -z "$DATABASE_URL" ]; then echo "Error: environment variable DATABASE_URL is not set"; exit 1; fi; echo "connected"; sleep 3600
```
```bash
docker build -t d-env demos/05-env
docker run -d --name d-env d-env
```
Expect: "needs the environment variable DATABASE_URL". Only a fingerprint is stored, never the value.
Fix by hand to see it work: `docker rm -f d-env && docker run -d --name d-env -e DATABASE_URL=db d-env`.

### 6. Invalid environment variable
The image sets `PORT=abc`, which is not a number.

`demos/06-envbad/Dockerfile`
```dockerfile
FROM alpine
ENV PORT=abc
CMD case "$PORT" in ''|*[!0-9]*) echo "invalid value for environment variable PORT"; exit 1;; esac; echo "listening"; sleep 3600
```
```bash
docker build -t d-envbad demos/06-envbad
docker run -d --name d-envbad d-envbad
```
Expect: "invalid value for the environment variable PORT".

### 7. Wrong start command (exit 127)
`demos/07-cmd/Dockerfile`
```dockerfile
FROM alpine
CMD ["no-such-command"]
```
```bash
docker build -t d-cmd demos/07-cmd
docker run -d --name d-cmd d-cmd
```
Expect: "command does not exist inside the image" + check CMD/ENTRYPOINT.

### 8. Script not executable (exit 126)
The script is created without `chmod +x`.

`demos/08-exec/Dockerfile`
```dockerfile
FROM alpine
RUN echo '#!/bin/sh' > /run.sh && echo 'echo hello' >> /run.sh
CMD ["sh", "-c", "/run.sh"]
```
```bash
docker build -t d-exec demos/08-exec
docker run -d --name d-exec d-exec
```
Expect: "exists but is not allowed to run" + `chmod +x`.

### 9. Port already in use
Two containers of the same image publish the same host port.

`demos/09-port/Dockerfile`
```dockerfile
FROM alpine
EXPOSE 80
CMD ["sleep", "3600"]
```
```bash
docker build -t d-port demos/09-port
docker run -d --name d-port1 -p 8099:80 d-port
docker run -d --name d-port2 -p 8099:80 d-port     # Docker error is expected
```
Expect: "Port 8099 is already used by another container" + `docker ps --filter publish=8099`.

### 10. Missing file or folder
The app reads a config file that was never copied in.

`demos/10-file/Dockerfile`
```dockerfile
FROM alpine
CMD cat /data/config.yml
```
```bash
docker build -t d-file demos/10-file
docker run -d --name d-file d-file
```
Expect: "looked for a file or folder that does not exist" (check COPY steps and `-v` mounts).

### 11. Permission denied
The app runs as `nobody` and writes into a folder only root may write to.

`demos/11-perm/Dockerfile`
```dockerfile
FROM alpine
RUN mkdir /data && chmod 755 /data
USER nobody
CMD echo "saving" > /data/app.db
```
```bash
docker build -t d-perm demos/11-perm
docker run -d --name d-perm d-perm
```
Expect: "not allowed to read or write a file or folder" + check volume permissions and `USER`.

### 12. Missing library
A real Python app that imports a package the image does not have.

`demos/12-module/app.py`
```python
import flask
```
`demos/12-module/Dockerfile`
```dockerfile
FROM python:3.13.0-alpine
WORKDIR /app
COPY app.py .
CMD ["python", "app.py"]
```
```bash
docker build -t d-module demos/12-module
docker run -d --name d-module d-module
```
Expect: "library the app needs is not installed" + rebuild the image.

### 13. Crash loop (restart count above 3)
The container always exits and Docker keeps restarting it.

`demos/13-loop/Dockerfile`
```dockerfile
FROM alpine
CMD ["sh", "-c", "exit 1"]
```
```bash
docker build -t d-loop demos/13-loop
docker run -d --name d-loop --restart always d-loop
```
Expect: "stuck in a crash loop … restarting will not fix it" + `docker update --restart=no d-loop`.

### 14. Keeps failing → tries, then escalates
`demos/14-again/Dockerfile`
```dockerfile
FROM alpine
CMD echo "api:8080 connect: connection refused"; exit 1
```
```bash
docker build -t d-again demos/14-again
docker run -d --name d-again d-again
```
Expect: restart → ⚠️ failed again → restart → 🆘 cannot be recovered ("Tried … times").

---

## C. Early warning only (container untouched)

### 15. Memory leak
Allocates 2 MB every second and never frees it.

`demos/15-leak/Dockerfile`
```dockerfile
FROM alpine
CMD i=0; while [ $i -lt 28 ]; do dd if=/dev/zero of=/dev/shm/leak$i bs=1M count=2 2>/dev/null; i=$((i+1)); sleep 1; done; sleep 3600
```
```bash
docker build -t d-leak demos/15-leak
docker run -d --name d-leak --memory 64m --memory-swap 64m --shm-size 128m d-leak
```
Expect: 🧠 "possible memory leak in d-leak" (about 1 min).

---

## D. Sentinel finds the mistakes BEFORE you build (`sentinel test`)

No `sentinel watch` and no container needed. Sentinel reads the Dockerfile, shows your file next to the proposed
fixed one, and writes it only when you answer `y` (a backup is kept). Each demo keeps its broken Dockerfile in
`broken/`; the first command copies it into place, so you can repeat the demo.

### 16. Many mistakes, one fix (offline)
Misspelled keywords, misspelled and wrongly capitalised file names, `apt-get install` without `-y`, and a command
written with single quotes. The folder holds `app.py` and `requirements.txt`.

`demos/16-test/broken/Dockerfile`
```dockerfile
FORM python:3.13-slim
WORKDI /app
COPPY requirments.txt .
RUN apt-get install curl
COPY App.py .
CMD ['python', 'app.py']
```
```bash
cp demos/16-test/broken/Dockerfile demos/16-test/Dockerfile
sentinel test demos/16-test --no-images      # shows the problems and both files, then asks: Apply? [y/N]
sentinel test demos/16-test --no-images      # run again after "y": no problems found
```
Expect: 6 problems, then a side-by-side view where every line on the right is corrected (8 fixes in 2 passes: the
spelling fixes let Sentinel see the two file names). Add `--yes` to apply without being asked.

### 17. Wrong image name (needs internet)
`demos/17-image/broken/Dockerfile`
```dockerfile
FROM pyhon:3.13.0-alpine
CMD ["python3", "-c", "print('hello from a fixed image name')"]
```
```bash
cp demos/17-image/broken/Dockerfile demos/17-image/Dockerfile
sentinel test demos/17-image --no-test       # asks Docker Hub for the nearest real image, pulls nothing
docker build -t d-image demos/17-image && docker run --rm d-image
```
Expect: "image pyhon:3.13.0-alpine does not exist … nearest real image: python:3.13.0-alpine", then the fixed file
builds and prints the message. Without `--no-test` Sentinel also pulls the similar images into a sandbox and
tests them first.

### 18. Start script never copied into the image
`app.py` is in the folder, but the Dockerfile never copies it, so the container would fail with "can't open file".

`demos/18-start/broken/Dockerfile`
```dockerfile
FROM python:3.13.0-alpine
WORKDIR /app
CMD ["python", "app.py"]
```
```bash
cp demos/18-start/broken/Dockerfile demos/18-start/Dockerfile
sentinel test demos/18-start --no-images
docker build -t d-start demos/18-start && docker run --rm d-start
```
Expect: "`app.py` is started here, but the Dockerfile never copies it into the image", with the proposed new line
`COPY app.py /app/app.py` on the right. After applying, the container prints `hello from app.py`.

---

## E. Docker Compose

### 19. A dependency is down → root cause, no blind restart
`demos/19-compose-cause/compose.yaml`: `web` depends on `db`; `db` dies after 5 s, `web` after 20 s.
```bash
sentinel watch --no-recover                                  # Terminal 1, start it first
docker compose -f demos/19-compose-cause/compose.yaml up -d  # Terminal 2
```
Expect: after about 20 s, "web failed because 'db' is down".
Turn monitoring off in `sentinel gui` first, or it restarts `db` while you watch.

### 20. A build fails → which service and which step
```bash
sentinel compose -f demos/20-compose-build/compose.yaml build
```
Expect: "The build of service 'api' failed at step 'RUN exit 3'".

### 21. Wrong image name in the compose file (needs internet)
```bash
cp demos/21-compose-image/broken/compose.yaml demos/21-compose-image/compose.yaml
sentinel compose -f demos/21-compose-image/compose.yaml up -d
```
Expect: `nginx:alpin` does not exist; choose 1 (`nginx:alpine`), the line is fixed and the service starts.

### 22

docker compose -f demos/22-compose-recover/compose.yaml up -d


## Summary table

| #     | Folder                                                     | Diagnosis                                   | Recovery                                      |
| ----- | ---------------------------------------------------------- | ------------------------------------------- | --------------------------------------------- |
| 1     | `01-restart`                                               | cannot reach another service                | `restart`                                     |
| 2     | `02-memory`                                                | out of memory                               | `raise_memory`                                |
| 3     | `03-health`                                                | health check failing                        | `restart`                                     |
| 4     | `04-rollback`                                              | bad build / command changed                 | `rollback`                                    |
| 5–6   | `05-env`, `06-envbad`                                      | missing / invalid env variable              | `give_up`                                     |
| 7     | `07-cmd`                                                   | command not found (127)                     | `give_up`                                     |
| 8     | `08-exec`                                                  | not executable (126)                        | `give_up`                                     |
| 9     | `09-port`                                                  | port already allocated                      | `give_up`                                     |
| 10–12 | `10-file`, `11-perm`, `12-module`                          | file missing / permission / library missing | `give_up`                                     |
| 13    | `13-loop`                                                  | crash loop                                  | `give_up`                                     |
| 14    | `14-again`                                                 | repeated failure                            | restart ×N, then `give_up`                    |
| 15    | `15-leak`                                                  | memory leak                                 | warning only                                  |
| 16–18 | `16-test`, `17-image`, `18-start`                          | mistakes in the Dockerfile before building  | one-click fix (you press Apply)               |
| 19–21 | `19-compose-cause`, `20-compose-build`, `21-compose-image` | Docker Compose problems                     | root cause / explanation / you pick the image |

**Not shown live:** `retry_pull` (registry unreachable or rate limit). A failed `docker run` never creates a
container, so there is nothing for Sentinel to watch. It is covered by the unit tests and by `python3 live_test.py`.

## Check results and clean up

```bash
sentinel history -n 20                                                   # all saved tickets
docker rm -f $(docker ps -aq --filter name=d-) 2>/dev/null               # remove every demo container
docker rmi -f $(docker images -q "d-*") 2>/dev/null                      # remove every demo image
for f in demos/19-*/compose.yaml demos/20-*/compose.yaml demos/21-*/compose.yaml; do [ -f "$f" ] && docker compose -f "$f" down; done
rm -f demos/16-test/Dockerfile demos/17-image/Dockerfile demos/18-start/Dockerfile demos/21-compose-image/compose.yaml   # the copies the demos made
```
Press Ctrl+C in Terminal 1 to stop Sentinel.

**Backup if the live demo fails:** `sentinel demo` (a 10-second self-running demo).
**Fully automatic version:** `python3 live_test.py` (creates, breaks and checks everything, about 4 minutes).
