# The graphical interface

```bash
sentinel gui                    # opens http://127.0.0.1:8765 in your browser
sentinel gui --start --no-recover   # also start monitoring right away, in monitor-only mode
sentinel gui --port 9000 --no-browser
```

`sentinel gui` keeps running in its terminal window: it **is** the monitor. Closing the browser tab does not stop monitoring; closing the terminal (or pressing Ctrl+C) does.

## Access and safety

- The page only listens on `127.0.0.1`, so other computers cannot reach it.
- Every request needs a random token that is created each time `sentinel gui` starts. It is part of the address that is printed and opened (`http://127.0.0.1:8765/#token=…`). The part after `#` is never sent over the network. If you open the page without it you are told to use the printed link.
- Requests from other websites are refused (Host and Origin are checked), and request bodies must be small JSON.
- Secrets you type (Telegram token, SMTP password, webhook address) are saved in `config.json` next to the database, readable only by you, and are **never sent back** to the page.
- The interface never starts, stops or changes a container by itself. Only the monitoring mode you choose does, exactly as `sentinel watch` does: **Monitor only** never changes a container; **Automatic recovery** restarts, rolls back or raises the memory limit when it is safe.

## Pages

| Page | What it does |
|---|---|
| Dashboard | Start / stop monitoring, what is set up (Docker, Ansible, alerts), containers, latest activity |
| Problems | Every diagnosed failure: cause, suggested fix and command, last log lines |
| Recovery history | What Sentinel did (or only suggested) and how it ended |
| Activity log | Everything Sentinel reports while running |
| People & alerts | Allow Telegram numbers, see web sign-ups, send a test message |
| Settings | Alert tokens, email, recovery limits, retention |
| Database | Health, backup, delete data older than N days, delete chosen data permanently |

## If something looks wrong

- **"Lost connection"**: `sentinel gui` is no longer running. Start it again.
- **Docker "not reachable"**: start Docker. Monitoring keeps retrying and connects by itself.
- **A setting says "set by the environment"**: that variable is set in your terminal / `.env`, which takes priority over the saved value.
- **Port busy**: Sentinel uses the next free port and prints the address.
- The page is built from `frontend/`. A source checkout without `npm run build` shows a page that says how to build it; installed copies already contain it.

## For developers

API routes and security rules are documented at the top of `sentinel/interface/api.py`. The page source is in `frontend/` (see `frontend/README.md`).
