# Ansible: k3s + DockSentinel on a VM

**Ansible** runs the same list of steps (a *playbook*) on any machine over SSH, so the
setup is repeatable instead of typed by hand. **k3s** is a small, real Kubernetes that
fits on a 4 GB VM.

`site.yml` runs three roles in order:

| Role | What it does |
|---|---|
| `k3s` | installs k3s, waits for the node, saves a kubeconfig for your laptop in `ansible/.kube/k3s.yaml` |
| `docksentinel` | builds the controller image on the laptop, copies + imports it into k3s, applies `install.yaml`, creates the Telegram Secret from your env vars |
| `demo` | deploys the demo apps (`web`, `api`, `memory-app`) and the `api-secret` |

## Commands

```bash
# 0. one-time: Ansible in its own venv (no sudo)
python3 -m venv ~/.venvs/ansible && ~/.venvs/ansible/bin/pip install ansible-core
export PATH=$HOME/.venvs/ansible/bin:$PATH

# 1. a VM (needs Multipass: `sudo snap install multipass`)
multipass launch 24.04 --name dockvm --cpus 2 --memory 4G --disk 20G
multipass exec dockvm -- bash -c "cat >> ~/.ssh/authorized_keys" < ~/.ssh/id_ed25519.pub
multipass list                      # note the IPv4 address

# 2. put that address in inventory.ini (REPLACE_WITH_VM_IP)

# 3. run it (Telegram variables are optional; without them alerts stay on the console)
source ~/.docksentinel.env
cd ansible && ansible-playbook site.yml

# 4. use the new cluster from your laptop
export KUBECONFIG=$PWD/.kube/k3s.yaml
kubectl get nodes && kubectl -n docksentinel logs deploy/docksentinel
```

A cloud VM works the same way: put its public IP and SSH user in `inventory.ini`.
The playbook is safe to run again; finished steps are skipped.
Secrets are read from your environment and never written to Git (`no_log` hides them in output).
