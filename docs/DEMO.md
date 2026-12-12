# DockerSentinel – Demo Runbook

Copy and paste the commands in order. Each demo lists **what to run**, **what you should see**
and **how to clean up**.

- **Terminal 1** runs Sentinel (`watch`). Leave it open.
- **Terminal 2** runs the demo commands.
- Desktop pop-ups show the alerts.

> Rule 1: Sentinel recognises an app by its **container name**. Reuse the same name inside a demo.
> Rule 2: Sentinel can roll back only to a version that ran well for **30 s** while `watch` was running.

---

## 0. Before the review (once, about 5 min)

Terminal 2:
```bash
cd /path/to/DockerSentinel
python3 -m sentinel notify-test                  # a pop-up appears; also tests the webhook if WEBHOOK_URL is set
docker pull alpine                               # so no download happens during the demo
# write the demo app's working Dockerfile (used again after demos 3 and 4)
printf 'FROM alpine\nWORKDIR /app\nCOPY config.txt .\nCOPY app.sh .\nCMD ["sh", "app.sh"]\n' > demo-app/Dockerfile
docker rm -f t-restart t-memory t-rollback t-config t-human t-failagain t-leak t-later t-often 2>/dev/null
python3 -m unittest discover -s tests -q         # should end with: OK
```

## PART 1: normal settings (demos 1–8)

### Terminal 1: start Sentinel
```bash
cd /path/to/DockerSentinel
python3 -m sentinel watch
```
You should see: `Desktop notifications: ON` and `Auto-recovery: ON`.

All the following commands go in **Terminal 2**:
```bash
cd /path/to/DockerSentinel
```

---

### Demo 1: temporary glitch → automatic **restart** (about 30 s)
```bash
docker run -d --name t-restart alpine sh -c 'if [ ! -f /tmp/started ]; then touch /tmp/started; echo "db:5432 connect: connection refused"; exit 1; fi; echo "app running"; sleep 3600'
```
**Expect:** 🔴 crashed ("connection refused") → Ansible `restart.yml` → ✅ **recovered** after 30 s.
```bash
docker ps --filter name=t-restart                # Status: Up
docker rm -f t-restart
```

---

### Demo 2: out of memory → automatic **memory increase** (about 30 s)
```bash
docker run -d --name t-memory --memory 32m --memory-swap 32m --shm-size 128m alpine sh -c 'rm -f /dev/shm/data; dd if=/dev/zero of=/dev/shm/data bs=1M count=40 2>/dev/null || exit 1; echo "loaded 40 MB"; sleep 3600'
```
**Expect:** 🔴 out of memory → `raise_memory.yml` (32 MB → 48 MB) → ✅ **recovered**.
```bash
docker inspect t-memory --format '{{.HostConfig.Memory}}'    # 50331648 = 48 MB
docker rm -f t-memory
```

---

### Demo 3: typo in the start command → automatic **command fix** (about 1 min)
```bash
printf 'FROM alpine\nWORKDIR /app\nCOPY config.txt .\nCOPY app.sh .\nCMD ["sh", "app.sh"]\n' > demo-app/Dockerfile
docker build -t demo-app -f demo-app/Dockerfile demo-app
docker run -d --name t-rollback demo-app
sleep 35                                          # saved as the "good" version
docker images sentinel-good                       # Sentinel kept a copy of the good image
```
Now break it with a typo, `sh` → `shh`:
```bash
sed -i 's/"sh", "app.sh"/"shh", "app.sh"/' demo-app/Dockerfile
tail -1 demo-app/Dockerfile                       # CMD ["shh", "app.sh"]
docker build -t demo-app -f demo-app/Dockerfile demo-app
docker rm -f t-rollback
docker run -d --name t-rollback demo-app          # Docker prints an error: expected
```
**Expect:** a ticket saying `shh` does not exist → Sentinel tests the last good command on a copy → re-creates the container with `sh app.sh`, keeping the new image → ✅ **recovered**.

To show the source fix, open `sentinel gui` → **Source fixes** → `t-rollback`, enter the full path of `demo-app`, and press **Apply and rebuild**.
```bash
docker logs t-rollback | tail -2                  # "App is running"
docker rm -f t-rollback
printf 'FROM alpine\nWORKDIR /app\nCOPY config.txt .\nCOPY app.sh .\nCMD ["sh", "app.sh"]\n' > demo-app/Dockerfile
```

---

### Demo 4: file removed from the Dockerfile → automatic **rollback** (about 1 min)
```bash
docker build -t demo-app -f demo-app/Dockerfile demo-app
docker run -d --name t-config demo-app
sleep 35
sed -i '/COPY config.txt/d' demo-app/Dockerfile   # break it
docker build -t demo-app -f demo-app/Dockerfile demo-app
docker rm -f t-config
docker run -d --name t-config demo-app
```
**Expect:** ticket "Dockerfile step REMOVED: COPY config.txt ." → `rollback.yml` → ✅ **recovered**.
```bash
docker logs t-config | tail -2                    # "App is running"
docker rm -f t-config
printf 'FROM alpine\nWORKDIR /app\nCOPY config.txt .\nCOPY app.sh .\nCMD ["sh", "app.sh"]\n' > demo-app/Dockerfile
```

---

### Demo 5: brand-new app that cannot start → **human needed, no blind restarts** (about 10 s)
There is no earlier good version to go back to, so Sentinel does not guess.
```bash
docker run -d --name t-human alpine no-such-command
```
**Expect:** "The command the container tries to run does not exist inside the image" plus the fix → 🆘 **cannot be recovered automatically**.
```bash
docker rm -f t-human
```

---

### Demo 6: keeps failing → **tries, then escalates** (about 1–2 min)
```bash
docker run -d --name t-failagain alpine sh -c 'echo "api:8080 connect: connection refused"; exit 1'
```
**Expect:** 🔴 crashed → restart → ⚠️ **FAILED AGAIN after recovery** → restart → 🆘 **cannot be recovered automatically** ("Restarted twice and it failed again each time").
```bash
docker rm -f t-failagain
```

---

### Demo 7: memory leak → **early warning** (about 1–1.5 min)
```bash
docker run -d --name t-leak --memory 64m --memory-swap 64m --shm-size 128m alpine sh -c 'i=0; while [ $i -lt 28 ]; do dd if=/dev/zero of=/dev/shm/leak$i bs=1M count=2 2>/dev/null; i=$((i+1)); sleep 1; done; sleep 3600'
```
**Expect:** 🧠 **possible memory leak in t-leak**. This is a warning only, so the container is not touched.
```bash
docker rm -f t-leak
```

---

### Demo 8: recovers, then breaks again a bit later → **"failed again" and escalation** (about 3–4 min)
Answers the question "what if it breaks after a minute?".
```bash
docker run -d --name t-later alpine sh -c 'echo "app running"; sleep 30; echo "db:5432 connect: connection refused"; exit 1'
```
**Expect:**
1. After 30 s: 🔴 crashed → Action 1/3 restart → ✅ recovered
2. 30 s later: ⚠️ **FAILED AGAIN after recovery** → Action 2/3 → ✅
3. Again: ⚠️ FAILED AGAIN → Action 3/3 → ✅
4. Again: 🆘 **cannot be recovered automatically** ("Tried 3 times")
```bash
docker rm -f t-later
python3 -m sentinel history -n 5                  # all saved tickets
```

---

## PART 2: short demo settings (demos 9–10)

Stop Sentinel in **Terminal 1** with **Ctrl+C**, then start it with short limits:
```bash
SENTINEL_INCIDENT_MINUTES=0.5 SENTINEL_CRASH_THRESHOLD=2 SENTINEL_CRASH_PERIOD_MINUTES=10 python3 -m sentinel watch
```
- Incident window: 30 s instead of 10 min
- Crash threshold: more than 2 crashes in 10 min instead of more than 5 in 60 min

---

### Demo 9: crash after the monitoring window → **treated as a new incident** (about 2 min)
```bash
docker run -d --name t-window alpine sh -c 'echo "app running"; sleep 45; echo "db:5432 connect: connection refused"; exit 1'
```
**Expect:**
1. About 45 s: 🔴 **crashed** → Action **1/3** restart → ✅ recovered
2. About 1.5 min: 🔴 **crashed** again, *not* "failed again", and Action **1/3** again, because more than 30 s passed.

Keep it running, because Demo 10 continues from here.

---

### Demo 10: crashing too often → **owner alerted, repairs stop** (about 1 more min)
Continue watching `t-window` from Demo 9.

**Expect** at the 3rd crash (about 2.5 min after the start):
🆘 **"t-window is crashing too often"**: "It crashed 3 times in the last 10 minutes (threshold: 2) … auto-recovery is paused for this container."
No more repairs. The container stays stopped so the owner can look at it.
```bash
docker ps -a --filter name=t-window               # Exited, Sentinel left it alone
docker rm -f t-window
```

---

## Finish
```bash
python3 -m sentinel history -n 10                 # the saved tickets
printf 'FROM alpine\nWORKDIR /app\nCOPY config.txt .\nCOPY app.sh .\nCMD ["sh", "app.sh"]\n' > demo-app/Dockerfile
docker rm -f t-restart t-memory t-rollback t-config t-human t-failagain t-leak t-later t-window 2>/dev/null
```
Press Ctrl+C in Terminal 1 to stop Sentinel.

---

## If something goes wrong live

| Problem | Fix |
|---|---|
| Nothing happens in Terminal 1 | `watch` must be started **before** `docker run`. Restart it, then rerun the demo. |
| No pop-up | Run `python3 -m sentinel notify-test` and check that `notify-send` is installed. |
| Demo 3 or 4 restarts instead of rolling back | You did not wait 25 s on the good version, or you used a different container name. |
| `docker build` still uses the old command | Check that `tail -1 demo-app/Dockerfile` shows the change, then rebuild with `-f demo-app/Dockerfile demo-app`. |
| Live demo fails completely | Backup: `python3 -m sentinel demo` (a 10-second self-running demo). |

### What each demo proves
| Demo | Shows |
|---|---|
| 1, 2, 3, 4 | Automatic recovery: restart, more memory, command fix, rollback (Ansible) |
| 3, 4 | Ensemble diagnosis: *how* it failed and *what changed* |
| 5, 6 | Knows when **not** to repair, and escalates to a human |
| 7 | Memory leak warning before the crash |
| 8 | Failures soon after a recovery are linked ("failed again") |
| 9 | After the monitoring window, a crash is a new incident |
| 10 | Crash threshold: stops repairing and alerts the owner |
