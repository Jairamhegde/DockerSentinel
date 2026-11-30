# docksentinel init

Reads a Node.js or Python repo and generates the files needed to run it on Kubernetes.
No AI: the analyzer uses file names, `package.json` and regexes, and the generator fills Jinja2 templates.

```bash
pip install -e cli
docksentinel init path/to/repo --dry-run       # show what was detected, write nothing
docksentinel init path/to/repo --image ghcr.io/you/app
```

Creates `Dockerfile`, `.dockerignore`, `k8s/deployment.yaml` (opt-in label, readiness probe,
requests/limits, no `:latest`), `k8s/service.yaml` and `.github/workflows/build.yml`
(build, tag with the commit SHA, push to GHCR, deploy). It **refuses to overwrite** any
existing file and writes nothing in that case. Try it on `cli/examples/sample-node-app`
(copy it first, since `init` writes into the folder you point it at).

Detected: stack and version (Node 20 or older is bumped to 22 LTS with a note), start/build
command, port (`listen(3000)`, `PORT || 3000`, ...), env vars (`process.env.X`, `.env.example`),
database dependencies (pg, mysql2, mongoose, redis, ...). Tests: `pytest cli/tests`.
