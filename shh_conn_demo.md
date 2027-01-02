## Connect to vm
```bash
ssh -i ~/.ssh/sentinel_demo -p 2201 demo@127.0.0.1
# loads private key, then open GUI in the same terminal without asking password
eval "$(ssh-agent -s)" && ssh-add ~/.ssh/sentinel_demo
sentinel gui
```
## How both machines connects??
a private key will be generated seperately in both machines, and then a public key which is same will be kept in both the machines
when the machines tries to login to VM they perform encription/decreption operation and then it gets connected without asking password
