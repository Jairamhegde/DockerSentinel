# DockerSentinel

Monitor Docker containers on your computer and on registered Linux machines over SSH. Choose a machine in the dashboard to see its containers, diagnose crashes, compare previous runs and review recovery attempts. Sentinel stores the history on the computer running the dashboard.

**Start here:** [Install](#install-from-source) · [Run locally](#run-locally) · [Connect another laptop](#connect-another-laptop) · [Demo recovery](#try-a-restart) · [Troubleshooting](#troubleshooting) · [Development](#development)

| Mode | What it does | What it can change |
|---|---|---|
| Local monitoring | Watches the Docker Engine selected by your environment | Monitor only diagnoses and saves history |
| Local recovery | Uses diagnosis rules and supported recovery playbooks | Can restart, adjust memory or roll back, depending on the failure |
| SSH monitoring | Watches one or more registered destinations and retries independently | Read-only Docker monitoring |
| SSH recovery in the GUI | Confirms a manual restart or watches for a new crash | Starts an eligible exited container on the selected machine |

The project is in alpha. Live recovery has been exercised through SSH on one Ubuntu laptop. Verification on two independent Docker Engines is pending.

## How it works

1. **Select a machine.** The GUI lists local Docker and registered SSH destinations. Selecting a machine loads its current containers. Start monitoring to capture new failures.
2. **Detect a failure.** Sentinel listens for Docker events and periodically checks for containers that failed to start. Each SSH watcher retries its connection independently.
3. **Diagnose the problem.** Sentinel gathers available Docker state, exit codes and recent logs. When a good snapshot exists for the same application on that machine, Sentinel compares settings to explain what changed.
4. **Save a ticket.** Open **Recovery reports** for the diagnosis and suggested fix. Machine IDs keep histories separate even when container names match.
5. **Verify recovery.** If you authorize an SSH restart, Sentinel checks the target, starts the exited container and observes it for four seconds. The recovery history records the result. Use **Event log** for connection changes.

## Install from source

Use a Linux terminal. Laptop A runs Python, Sentinel and your browser. Laptop B runs Docker and an SSH server. You can start with just laptop A.

### 1. Prepare Ubuntu

Install the controller tools. Python 3.9 or newer is required. Use a Python version supported by your installed Docker SDK.

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip openssh-client
python3 --version
```

For local monitoring or the laptop demo, check Docker on laptop A. For remote monitoring, check Docker on laptop B. If Docker is missing on a fresh Ubuntu system, one installation option is:

```bash
sudo apt install -y docker.io
sudo systemctl enable --now docker
```

Keep an existing working Docker installation. Run these checks as the account that will use Docker:

```bash
docker version
docker --host unix:///var/run/docker.sock info
```

Look for the **Server** section. If Docker is running but socket access is denied, an administrator can grant the trusted demo account Docker access with `sudo usermod -aG docker "$USER"`. Membership grants administrative control of that machine. Log out and back in before checking again.

### 2. Install this checkout

For a new checkout, clone the development branch containing the SSH dashboard:

```bash
git clone --branch feature/ui-redesign https://github.com/amithm18/DockerSentinel.git
cd DockerSentinel
```

If you already have the project, open its folder instead. From the repository root run:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
python -m sentinel --help
```

The command list should include `host`, `watch`, `history` and `gui`. The package includes the compiled GUI. Node.js is only needed for frontend development.

In each new terminal running Sentinel, return to the checkout and activate the environment. Adjust the folder if you cloned elsewhere.

```bash
cd /path/to/DockerSentinel
source .venv/bin/activate
```

## Run locally

Start with the simulated demo or launch the dashboard. The demo uses a fake app and takes about ten seconds.

```bash
python -m sentinel demo
python -m sentinel gui
```

Open the private link printed by the terminal if the browser does not open. The dashboard binds to the controller's loopback address, normally port 8765. Keep the link private. On **Home**, select **This computer**, choose **Monitor only** and start monitoring. Closing the browser tab leaves the server running. Press Ctrl+C in the server terminal to exit.

Choose one of the following alternatives for a terminal-only session or a different launch mode:

```bash
sentinel gui --start --no-recover    # start local monitoring and disable SSH recovery
sentinel gui --no-browser --port 8766
sentinel check                       # inspect once
sentinel watch --no-recover          # keep watching locally without changing containers
sentinel history -n 10
```

Use one watcher per Docker Engine during a demo. The local `sentinel watch` command enables recovery by default. To use local Ansible recovery, install the optional tools first:

```bash
sudo apt install -y ansible
ansible-galaxy collection install community.docker
ansible-playbook --version
sentinel watch
```

SSH restart uses the Docker SDK through OpenSSH. It does not require Ansible on laptop B.

## Connect another laptop

### On laptop B (the Docker machine)

Connect both laptops to a network where A can reach B. Install and start OpenSSH Server on B. Check the output for the username, LAN address and SSH host fingerprint.

```bash
sudo apt install -y openssh-server python3
sudo systemctl enable --now ssh
whoami
hostname -I
sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
docker --host unix:///var/run/docker.sock info
```

Use B's LAN address, not a Docker bridge address. Allow SSH from A if a firewall or router blocks it. Sentinel uses OpenSSH Unix socket forwarding to reach Docker. Keep the Docker socket private. Across different networks, use an existing private route such as a VPN and substitute its address below.

### On laptop A (the controller)

Replace the example values with B's username and address. For a single-laptop practice run with SSH enabled, use `REMOTE_USER="$USER"`, `REMOTE_IP=127.0.0.1` and `MACHINE=ubuntu-laptop`.

```bash
REMOTE_USER=dev
REMOTE_IP=192.168.1.20
MACHINE=lab
```

Use an existing key or create a dedicated key once. If the file already exists, keep it. Compare the fingerprint in the first SSH prompt with the one displayed on B before accepting it. The account password installs the public key. The key passphrase unlocks your private key on A.

```bash
test -f ~/.ssh/sentinel_demo || ssh-keygen -t ed25519 -f ~/.ssh/sentinel_demo
ssh-copy-id -i ~/.ssh/sentinel_demo.pub "$REMOTE_USER@$REMOTE_IP"
ssh-add ~/.ssh/sentinel_demo
ssh -o BatchMode=yes "$REMOTE_USER@$REMOTE_IP" 'python3 --version && docker --host unix:///var/run/docker.sock info --format "{{.ID}}"'
```

If the agent is unavailable, run `eval "$(ssh-agent -s)"` followed by `ssh-add ~/.ssh/sentinel_demo`. Start the GUI from that terminal so it inherits the agent. Register each machine once:

```bash
python -m sentinel host list
python -m sentinel host add "$MACHINE" "$REMOTE_IP" --user "$REMOTE_USER" --port 22
python -m sentinel host test "$MACHINE"
python -m sentinel gui
```

Select the machine on **Home**. Check that the container names match `docker ps -a` on B. Choose **Monitor only** for live diagnoses. **Recovery reports** and **Event log** follow the machine selection. Saved tickets remain available during outages. Stop monitoring before changing mode. GUI monitoring lasts until stopped or until the GUI server exits.

For CLI monitoring, stop the GUI watcher for that destination first. Repeat `--host` to monitor multiple registered machines. Press Ctrl+C before running history commands in that terminal.

```bash
python -m sentinel watch --host lab
python -m sentinel watch --host ubuntu-laptop --host lab
python -m sentinel history --host lab
python -m sentinel history --host local
```

To remove a registration, stop its watchers and run `sentinel host remove lab`. Removing the registration keeps saved history in SQLite. Registering the name again assigns a new machine ID.

## Try a restart

Use a disposable Docker environment. On **Home**, select the SSH machine. Leave monitoring off for the manual test. Run this on the selected machine:

```bash
docker run -d --network none --name manual-demo alpine:3.21 sh -c 'if [ ! -e /once ]; then touch /once; exit 1; fi; exec sleep 300'
```

The first run exits deliberately. Click **Refresh**, choose **Restart** and confirm the machine and container. Sentinel checks the engine and container identity, starts the exited container, then verifies its state for four seconds. Open **Recovery reports** to see the result.

For automatic recovery, choose **Monitor + auto-restart** on an isolated demo machine. This enables recovery for eligible crashes across the selected machine. Wait for **watching**, then run on that machine:

```bash
docker run -d --network none --name auto-demo alpine:3.21 sh -c 'if [ ! -e /once ]; then touch /once; sleep 4; exit 1; fi; exec sleep 300'
docker ps -a --filter name=demo
```

After ten seconds, refresh and check the ticket and action. Each demo creates a marker on the first run so the second start stays up for five minutes. Automatic mode allows one attempt per container ID per monitoring session. Docker-managed restart policies and auto-removed containers are skipped. To finish, stop monitoring and remove only these examples:

```bash
docker rm -f manual-demo auto-demo
```

See [GUI controls and API](docs/GUI.md#remote-recovery) and [local failure scenarios](docs/DEMO.md).

## Laptop connectivity demos

On Ubuntu, complete the SSH setup above with `127.0.0.1` and the registration
name `ubuntu-laptop`. In the project terminal, add a second destination on
an unused port. Skip the registration if it already exists.

```bash
python -m sentinel host add offline-demo 127.0.0.1 --port 22222 --user "$USER"
python -m sentinel watch --host ubuntu-laptop --host offline-demo
```

While the second connection retries, run this in another terminal:

```bash
docker run --rm --name office-demo alpine:3.21 sh -c 'sleep 5; echo "Demo failure"; exit 1'
```

Wait for the laptop ticket, then stop the watcher with Ctrl+C. Compare
`sentinel history --host ubuntu-laptop` with `sentinel history --host offline-demo`.
Only the first should gain a ticket. This checks isolation during an outage.

### Reconnect demo on Ubuntu

Use the existing `offline-demo` registration on port 22222. Watch it alone
for this test because the SSH forward below reaches the same Docker Engine
as `ubuntu-laptop`. In terminal 1 start the watcher and wait for the outage:

```bash
python -m sentinel watch --host offline-demo
```

In terminal 2 forward a loopback-only port to your existing SSH server.
Leave this command running. A successful forward normally stays quiet.

```bash
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:22222:127.0.0.1:22 "$USER@127.0.0.1"
```

In terminal 3 verify the host key for the new port against the laptop's
fingerprint before accepting it. Then trigger a failure after terminal 1
prints the back-online and watching messages. Retries start at 30 seconds
and double to a maximum of five minutes.

```bash
sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
ssh -p 22222 "$USER@127.0.0.1" 'echo connected'
docker run --rm --name reconnect-demo alpine:3.21 sh -c 'sleep 5; exit 1'
python -m sentinel history --host offline-demo
```

After the ticket appears, press Ctrl+C in terminal 2. Expect a new outage
warning in terminal 1. Stop the watcher there with Ctrl+C. The temporary
forward ends with terminal 2's SSH command.

### Verify two independent Docker Engines

Use a second Linux VM or server with SSH socket forwarding, Docker access and
a verified host key. Register it as `lab` using the laptop connection instructions.
Stop other Sentinel watchers during this check. Run `docker pull alpine:3.21`
on each machine first. From the checkout with the virtual environment active:

```bash
python -m sentinel host test lab
python -m demos.two_engines ubuntu-laptop lab
python -m demos.recovery ubuntu-laptop lab  # restart on lab and verify isolation
```

The demo checks both Engine IDs before creating containers. The laptop and
its port 22222 forward share an ID, so that pair will be rejected. Once both
watchers subscribe, the demo runs a disposable container with the same random
name on each engine. The first exits with code 1 and the second with code 2.
A pass requires two tickets with the correct machine IDs and exit codes.
The watcher stops automatically and the tickets remain in history.

The recovery demo starts the exited example on lab, verifies the first machine
stayed stopped, checks the action history and removes its example containers.
For the final live check, keep one watcher active on each machine, temporarily
disconnect the lab network and verify that the first machine still receives
events. Reconnect lab and wait for the online message before the next crash.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `python` missing or `host` is an invalid command | From the checkout run `source .venv/bin/activate` and `python -m sentinel --help`. Try `.venv/bin/python -m sentinel host list` directly. |
| SSH agent refused a key | Run `ssh-add -l`, load your chosen key with `ssh-add ~/.ssh/sentinel_demo` and repeat `sentinel host test NAME`. A warning followed by a successful test means another key worked. |
| SSH works but the GUI says Offline | Check the account can run Docker without sudo on B, the socket is at `/var/run/docker.sock`, and SSH permits Unix socket forwarding. Restart the GUI from the terminal containing your agent. |
| Port refused or connection timed out | Check B's SSH service, address and port. Verify the host key for the exact address and port. Watchers retry after 30 seconds, doubling to five minutes. |
| No new tickets | Start monitoring before reproducing the failure. Check the selected machine, including `local` versus a loopback registration. |
| No Restart button | Use an SSH destination with an exited container, stop monitor-only mode and check whether the GUI was launched with `--no-recover`. |
| Logs unavailable | Repeat the example without `--rm` so Docker retains the container. |
| GUI requests a private link | Open the full URL from the active server terminal. Use `--port 8766` if needed. |

## Settings and data

No configuration file is required. Optionally copy [.env.example](.env.example)
to `.env` in the launch directory and configure local notifications. The
terminal environment takes precedence. Keep webhook URLs, tokens and keys private.
Set `SENTINEL_DB` to an absolute file path to use a separate demo database.
Use the same database in each terminal that shares registrations or history.

### Command reference

| Command | Purpose |
|---|---|
| `sentinel test --no-images --no-test FOLDER` | Inspect Dockerfiles offline without pulling or testing image suggestions. Use `sentinel test --help` for more options. |
| `sentinel notify-test` | Send a test pop-up and a test webhook message |
| `sentinel gui [--start] [--no-recover] [--port N] [--no-browser]` | The graphical interface |
| `sentinel build [docker build options] FOLDER` | `docker build` that offers a fix when an image in the Dockerfile does not exist (for example `FROM pyhon`) |
| `sentinel compose up\|build\|create\|pull [options]` | `docker compose` that offers the nearest real images for a missing one and explains a failure by service |
| `sentinel check-source [FOLDER]` | Check the image names in your Dockerfile and compose files before building |
| `sentinel try-image IMAGE --container NAME [--replace]` | Test a new image next to the running container before using it ([details](sentinel/WHAT_IT_HANDLES.md)) |
| `sentinel db check` / `backup` / `prune --days N` / `truncate --all` | Look after the database ([docs/database.md](docs/database.md)) |

Tickets are stored in `~/.docker-sentinel/sentinel.db` (Windows: `%LOCALAPPDATA%\\DockerSentinel`) and kept until you remove them.

### Alerts

- **Desktop pop-ups** (Linux, needs `notify-send`): on by default. Turn them off in **Settings** or with `SENTINEL_DESKTOP=0`.
- **Webhook:** set the address in **Settings** or with `WEBHOOK_URL`. Alerts are saved in the database first, retried for up to 24 hours when the receiver is unreachable, and each carries an `id` (delivery is at least once).

Upgrading from 0.5: desktop pop-ups and the webhook are now the only alert channels. The `sentinel users` and `sentinel web` commands were removed, and saved alert recipients are deleted from the database.

### Fixing a broken start command

When a start command cannot run (a spelling mistake or a wrong file name), Sentinel tries a fix on a throwaway copy of the container first:

- **The command from the last good run** is applied automatically if the copy works.
- **A guess** from a similar name (`slep` → `sleep`, `ap.py` → `app.py`) is only reported.

The **Source fixes** page then shows the wrong line in your Dockerfile or compose file. **Apply and rebuild** changes that line, builds a new image, tests it and replaces the container, keeping a backup of the file and the old container.

**What it handles:** which failures it fixes by itself and which it only reports: [sentinel/WHAT_IT_HANDLES.md](sentinel/WHAT_IT_HANDLES.md).

## Architecture

The React interface calls a token-protected Python API on laptop A. Local
monitoring uses the Docker SDK and optional Ansible playbooks. Each SSH watcher
uses its own socket forward and event stream. Evidence, snapshots, diagnoses
and recovery actions are stored in SQLite on A with the machine ID.

| Area | Location |
|---|---|
| CLI, registry, SSH sessions | [cli.py](sentinel/cli.py), [hosts.py](sentinel/hosts.py), [remote.py](sentinel/remote.py) |
| Detection and diagnosis | [monitoring](sentinel/monitoring/), [diagnosis](sentinel/diagnosis/) |
| Local playbooks and SSH restart | [recovery](sentinel/recovery/), [remote restart](sentinel/recovery/remote.py) |
| Storage, GUI and API | [database](docs/database.md), [interface](sentinel/interface/), [React source](frontend/src/) |

## Development

From the repository root with the virtual environment active:

```bash
python -m pip install -r requirements-dev.txt
python -m pip install -e .
python -m pytest tests/test_hosts.py -q
python -m pytest
```

Allow local loopback sockets for API and webhook tests. For frontend changes,
use Node 22.14 or a compatible recent Node release with npm:

```bash
cd frontend
npm ci
npm test
npm run build
cd ..
python -m sentinel gui
```

Commit the generated `sentinel/interface/static/` files with the React changes.
For live editing, start `sentinel gui --no-browser --port 8765` in one terminal.
In another, run `cd frontend` and `npm run dev`. Append the GUI's private
`#token=…` fragment to the Vite address in your own browser. See the
[frontend guide](frontend/README.md) for details.

## License

[MIT](LICENSE)
