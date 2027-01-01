# The graphical interface

```bash
sentinel gui                        # opens http://127.0.0.1:8765 in your browser
sentinel gui --start --no-recover   # also start monitoring right away, in monitor-only mode
sentinel gui --port 9000 --no-browser
```

`sentinel gui` keeps running in its terminal window: it **is** the monitor. Closing the browser tab does not stop monitoring; closing the terminal (or pressing Ctrl+C) does.

## Access and safety

- The page only listens on `127.0.0.1`, so other computers cannot reach it.
- Every request needs a random token that is created each time `sentinel gui` starts. It is part of the address that is printed and opened (`http://127.0.0.1:8765/#token=...`). The part after `#` is never sent over the network. If you open the page without it you are told to use the printed link.
- Requests from other websites are refused (Host and Origin are checked), and request bodies must be small JSON.
- The webhook address is saved in `config.json` next to the database, readable only by you, and is **never sent back** to the page (the page only learns that one is saved).
- The interface changes a container only when you ask it to: through the monitoring mode you choose, or by pressing **Replace** after a passed pre-deploy check (it asks first, and keeps the old container), or by pressing **Apply and rebuild** on the Source fixes page (or **Apply fix to source** beside a suggested fix). **Monitor only** never starts a test copy or changes a container by itself.
- Your source files are changed only by **Apply and rebuild**: one line of a Dockerfile or compose file, in a folder you entered. A backup is saved in the `backups` folder next to the database, and the file is put back if the build or the test fails.
- Fonts and scripts are bundled in the package. The page loads nothing from the internet.

## Pages

| Page | What it does |
|---|---|
| Home | Start or stop monitoring and choose the mode, see every container with its state, read the diagnosis and the action taken for the selected one, see the quarantined (kept) containers and the latest events |
| Recovery reports | A report for every problem: diagnosis, what changed since the last working version, the suggested fix with a copyable command, the recovery steps taken, the kept container, and the container logs. Also the full recovery history |
| Source fixes | **Check my image names**: enter your project folder to check the `FROM` and `image:` lines before building (a compose project's build contexts too, and names that come from a variable); a name that does not exist gets the nearest real images, with scores and a sandbox test, and **Change ... to this** edits the line (backup kept, nothing built). Below it: start commands Sentinel corrected, or has a tested suggestion for. Enter your project folder to see the Dockerfile or compose file and the change it needs. **Apply and rebuild** changes the line, builds a new image, tests it on a copy and replaces the container. For Docker Compose projects it changes the file and shows the command to run. The same change is offered as one click, **Apply fix to source**, on a container's page and in its report |
| Pre-deploy check | Test a new image in a separate container for 30 s (no ports, no volumes, removed afterwards), see why it failed and how to fix it, and, if it passed, replace a running container with it. The old container is kept so you can go back |
| Settings | Where alerts go: desktop pop-ups (Linux, on by default, can be turned off) and a webhook address, each with a test, the webhook queue (delivered, waiting, failed, with **Retry failed**), and which kinds of alert are sent. The database tools (backup, delete old data) are in a folded section at the bottom |
| Event log | Everything Sentinel reports while running (the link at the top right) |

A check you start has its own address (`#/check/<id>`), so a reload or a shared link shows the same check. Addresses from the first version of the interface (`#/tickets`, `#/people`, ...) still work.

## Alerts

| Channel | What happens |
|---|---|
| Desktop pop-up | Linux, through `notify-send`. On by default. At most one "failed" pop-up per container per minute; "cannot be recovered" is marked urgent |
| Webhook | A JSON message to your address (Slack, Discord, your own service). It is saved in the database first, so a restart or outage loses nothing. A temporary problem is retried for up to 24 hours; a refusal such as 404 is marked failed at once, and **Retry failed** queues it again |

Password-like values are hidden in both. Each webhook message has an `id`, because a message can occasionally arrive twice. Alerts are sent only while monitoring is running.

## If something looks wrong

- **"Lost connection"**: `sentinel gui` is no longer running. Start it again.
- **"Waiting for Docker"**: start Docker. Monitoring keeps retrying and connects by itself.
- **A setting says "set by the environment"**: that variable is set in your terminal or `.env`, which takes priority over the saved value.
- **Replace is not offered**: replacing a container needs Ansible, and it never replaces containers managed by Docker Compose.
- **No pop-up**: press **Send test** in Settings. Pop-ups need `notify-send` and a logged-in desktop.
- **Webhook alerts not arriving**: Settings shows how many are waiting or failed and the last problem.
- **Port busy**: Sentinel uses the next free port and prints the address.
- The page is built from `frontend/`. A source checkout without `npm run build` shows a page that says how to build it; installed copies already contain it.

## For developers

The API (JSON, every route needs the token header):

| Route | What it does |
|---|---|
| `GET /api/status`, `POST /api/watcher/start` and `/stop` | Monitoring state and mode, switch monitoring on or off |
| `GET /api/containers`, `/api/tickets[/<id>]`, `/api/actions`, `/api/events` | Containers, saved problems, recovery history, activity log |
| `GET/PUT /api/settings`, `POST /api/notify/test` | Settings (secrets are never sent back), send a test alert |
| `GET /api/db`, `POST /api/db/backup`, `/prune`, `/truncate` | Database health and care |
| `POST /api/checks`, `GET /api/checks/<id>`, `POST /api/checks/<id>/replace` | Pre-deploy check of a new image, and replacing a container with it |
| `GET /api/corrections[/<id>]`, `POST .../folder`, `.../apply` | Corrected start commands and applying them to the source |
| `GET /api/image-suggestions[/<id>]`, `POST .../folder`, `.../choose` | Nearby images for a name that cannot be pulled, and choosing one |
| `POST /api/source-check`, `GET /api/source-check/<id>`, `POST .../choose` | Check the image names of a project folder, and change a line |

Security rules (see the top of `sentinel/interface/api.py`): 127.0.0.1 only, a random token per start, Host and Origin checks, small JSON bodies. The page source is in `frontend/` (see `frontend/README.md`). The look comes from the approved design: light blue and white, thin borders, Figtree and IBM Plex Mono.


## Remote recovery

Run the GUI on laptop A. On Home choose laptop B from the Machine menu.
For a local rehearsal choose the registered SSH destination `ubuntu-laptop`.
Viewing a list opens a temporary connection. Start monitoring to subscribe
to new Docker events. Use one watcher per destination for the demo.

- **Monitor only** collects tickets and blocks restart controls on this machine.
- **Monitor + auto-restart** asks for confirmation. Once the stream is watching,
  a fresh crash can cause one start per container ID for the session. Containers
  managed by Docker restart policies, automatically removed containers and
  Sentinel's own candidates and archives are skipped. The event watcher ignores
  user kills. A second crash is diagnosed but does not cause a retry loop.
- **Stop monitoring** ends the selected GUI session. Switching machines or
  closing the tab leaves monitoring active until you stop it or exit the GUI
  server. Reconnecting preserves the attempt limit. Starting a new session resets it.
- **Restart** is available for eligible exited containers when monitoring is
  off or automatic. Confirm the machine and container. Sentinel verifies the
  Engine ID, full container ID, name and exit state over SSH before starting it.
  It checks that the same run stays up for four seconds and checks Docker health
  where configured. Review failures and uncertain outcomes before retrying.
  Recovery reports shows the selected machine's history. Manual restart uses
  the existing container and its original configuration.
- `sentinel gui --no-recover` disables both SSH recovery modes. The local
  watcher has its own settings. CLI SSH watchers observe only.

### Laptop demo

On the selected machine, run the following commands one at a time. The first
run creates a marker and deliberately exits with code 1. The next start
uses that marker and runs for five minutes. Use fresh names for each run.

```bash
docker run -d --network none --name manual-demo alpine:3.21 sh -c 'if [ ! -e /once ]; then touch /once; exit 1; fi; exec sleep 300'
```

Refresh Home after the exit. Click **Restart** beside manual-demo and confirm.
Verify the running state and the action under Recovery reports. Select
**Monitor + auto-restart** on an isolated demo machine, wait for **watching**,
then run:

```bash
docker run -d --network none --name auto-demo alpine:3.21 sh -c 'if [ ! -e /once ]; then touch /once; sleep 4; exit 1; fi; exec sleep 300'
```

Refresh after ten seconds. Check the ticket and automatic recovery result.
Stop monitoring, then remove the two demo containers on that machine:

```bash
docker rm -f manual-demo auto-demo
```

### Independent engine verification

Register two SSH machines with different Engine IDs and pull `alpine:3.21`
on each. Stop existing watchers. From the project root on laptop A run:

```bash
python -m demos.two_engines ubuntu-laptop lab
python -m demos.recovery ubuntu-laptop lab
```

The second command creates two disposable containers with the same name,
restarts the one on lab through the GUI API handler and checks that the first
one stayed exited. It verifies host-specific recovery history and removes
both examples. Both commands reject aliases of the same Engine.

### Remote API

Authenticated JSON requests use the local GUI token and origin checks.
`GET /api/hosts` lists IDs and names. Select a registered ID using `?host=ID`
on containers, tickets, individual tickets, actions and events. The container
response includes `engine`, `mode`, `connection`, `can_recover` and full remote IDs.
POST to `/api/remote/monitor`, `/api/remote/automatic` or `/api/remote/stop` with
`machine` (registration ID), `name` (registered name) and `engine` (Docker ID).
Stop only requires machine and name. POST `/api/remote/restart` additionally
requires `id` (full container ID) and `container` (container name).
