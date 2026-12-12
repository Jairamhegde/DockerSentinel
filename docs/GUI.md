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
- The **sending side** (the mail account and its password, the Telegram bot token) is not in the interface at all: it can neither be read nor changed there. Whoever runs DockerSentinel sets it once in a `.env` file (see below).
- The interface changes a container only when you ask it to: through the monitoring mode you choose, or by pressing **Replace** after a passed pre-deploy check (it asks first, and keeps the old container), or by pressing **Apply and rebuild** on the Source fixes page. **Monitor only** never starts a test copy or changes a container by itself.
- Your source files are changed only by **Apply and rebuild**: one line of a Dockerfile or compose file, in a folder you entered. A backup is saved in the `backups` folder next to the database, and the file is put back if the build or the test fails.
- Fonts and scripts are bundled in the package. The page loads nothing from the internet.

## Pages

| Page | What it does |
|---|---|
| Containers | Start or stop monitoring and choose the mode, see every container with its state, read the diagnosis and the action taken for the selected one, see the quarantined (kept) containers and the latest events |
| Recovery reports | A report for every problem: diagnosis, what changed since the last working version, the suggested fix with a copyable command, the recovery steps taken, the kept container, and the container logs. Also the full recovery history |
| Source fixes | Start commands Sentinel corrected, or has a tested suggestion for. Enter your project folder to see the Dockerfile or compose file and the change it needs. **Apply and rebuild** changes the line, builds a new image, tests it on a copy and replaces the container. For Docker Compose projects it changes the file and shows the command to run |
| Pre-deploy check | Test a new image in a separate container for 30 s (no ports, no volumes, removed afterwards), see why it failed and how to fix it, and, if it passed, replace a running container with it. The old container is kept so you can go back |
| Settings | Where alerts go: an email address, a phone number for Telegram, a webhook address (each optional, each with a test), and which kinds of alert are sent. The database tools (backup, delete old data) are in a folded section at the bottom |
| Event log | Everything Sentinel reports while running (reached from the Containers page) |

A check you start has its own address (`#/check/<id>`), so a reload or a shared link shows the same check. Addresses from the first version of the interface (`#/tickets`, `#/people`, ...) still work.

## Setting up the sending side (once, by whoever runs DockerSentinel)

People who want alerts only type WHERE to send them, in Settings. The accounts that SEND the alerts are set up once, outside the interface:

1. Copy `.env.example` to `.env`, either in the folder you start `sentinel` from or in the data folder (`~/.docker-sentinel/.env`, on Windows `%LOCALAPPDATA%\DockerSentinel\.env`).
2. Fill in `SENTINEL_TELEGRAM_TOKEN` (a bot from @BotFather) and the `SENTINEL_SMTP_*` lines (the mailbox alerts are sent from).
3. Restart `sentinel gui`.

`.env` is ignored by git, so the password is never pushed. The passwords are deliberately not written in the source code: code is published with the project. Until this is done, Settings says "Email cannot be sent yet" / "Telegram cannot send yet", and you can still add recipients.

To receive Telegram alerts a person adds their phone number in Settings, then opens the bot, presses Start and shares their number (Telegram only lets a bot write to people who started it).

## If something looks wrong

- **"Lost connection"**: `sentinel gui` is no longer running. Start it again.
- **"Waiting for Docker"**: start Docker. Monitoring keeps retrying and connects by itself.
- **A setting says "set by the environment"**: that variable is set in your terminal or `.env`, which takes priority over the saved value.
- **Replace is not offered**: replacing a container needs Ansible, and it never replaces containers managed by Docker Compose.
- **Port busy**: Sentinel uses the next free port and prints the address.
- The page is built from `frontend/`. A source checkout without `npm run build` shows a page that says how to build it; installed copies already contain it.

## For developers

API routes and security rules are documented at the top of `sentinel/interface/api.py`. The page source is in `frontend/` (see `frontend/README.md`). The look comes from the approved design: light blue and white, thin borders, Figtree and IBM Plex Mono.
