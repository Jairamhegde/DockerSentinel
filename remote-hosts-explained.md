# DockerSentinel on Many Machines: The Plan in Plain English

## 1. What DockerSentinel does today

As of 28 December 2026, the terminal can watch several registered machines
over SSH. It labels each problem with its machine and keeps separate histories.
The laptop demo caught a crash while another connection was offline.
See the [demo instructions](README.md#ssh-monitoring).

The local watcher has the following capabilities. The GUI now supports manual restart and opt-in automatic restart over SSH. See [the demo](docs/GUI.md#remote-recovery).

It does four jobs:

1. **Watches** the containers running on that computer.
2. **Finds out what went wrong** when a container stops or crashes, and what changed since it last worked.
3. **Fixes safe problems by itself**: it restarts the container, gives it more memory, or goes back to the last
   version that worked.
4. **Tells you** with a pop-up on your screen, and with a message to a web address if you set one up.

The remaining sections describe the target features and build order.

### What we will build next

Open the dashboard on laptop A, choose laptop B, and see its connection status,
containers and problem history. If laptop B disconnects, the dashboard should
mark it offline and let you switch back to laptop A. Recovery on laptop B
comes after we verify that the dashboard always targets the selected machine.

## 2. What we want

One copy of DockerSentinel, running on your computer, that can look after containers on **many machines**: your
own computer, an office server, a cloud server, a friend's laptop, and so on.

From one place you should be able to:

- see the containers on every machine,
- get told when something breaks, and on which machine,
- let Sentinel fix safe problems on that machine,
- open the Sentinel web page from any device, not only from the computer it runs on.

## 3. The main idea: one control center, many machines

Think of it like a **security guard in a control room** watching cameras in different buildings.

- The **control room** is your computer, where DockerSentinel runs. It keeps the history, makes the decisions,
  shows the web page and sends the alerts.
- The **buildings** are the other machines that run Docker.
- The **camera cables** are secure connections between the control room and each machine.

The other machines need very little:

- Docker (they already have it),
- a user account Sentinel can log in to,
- Python (most Linux machines already have it, and it is needed for the automatic fixes).

**Nothing extra has to be installed on them.**

## 4. How the machines connect

### The secure connection: SSH

To talk to another machine, Sentinel uses **SSH**. SSH is the standard, encrypted way to log in to a computer
from far away. Developers and system administrators use it every day.

Instead of a password, SSH uses a **key pair**:

- a **private key**, which stays secret on your computer (like your house key),
- a **public key**, which you put on each remote machine (like giving the lock a copy of your key's shape).

When Sentinel connects, the machine checks the key. If it matches, the door opens. No password is typed or saved
anywhere.

### What happens step by step

1. **You add a machine once.** For example: "add the machine called *office-server*, user *dev*, at address
   *192.168.1.20*".
2. **Sentinel tests the connection.** It checks that it can log in, that Docker answers, and that Python is there.
   It tells you in plain words if anything is missing.
3. **Sentinel starts watching.** For each machine, it opens a connection to that machine's Docker and listens for
   events like "container stopped" or "container ran out of memory".
4. **When something breaks**, Sentinel reads the logs and settings from that machine, works out the cause, and
   saves the result with the machine's name.
5. **If the problem is safe to fix**, Sentinel connects to that machine again and runs the fix there (restart,
   more memory, roll back, try the download again). The tool that does the fix is called **Ansible**. Sentinel
   already uses it on your own computer; now it does the same over SSH.
6. **You get an alert** that says which machine and which container. For example: "*web* on *office-server*
   crashed: out of memory. Sentinel gave it more memory and it is running again."

### When a machine goes offline

Machines lose power, restart or lose their network. When that happens:

- Sentinel sends you **one** alert: "*office-server* cannot be reached."
- It keeps watching all the other machines as normal.
- It quietly tries again: after 30 seconds, then less and less often, up to every 5 minutes.
- When the machine is back, you get a second alert, "*office-server* is back", and watching starts again.

### Same container name on two machines

Two machines can both have a container called *web*. Sentinel always keeps the machine name together with the
container name, so their histories never get mixed up.

## 5. Opening the web page from other devices

Today the Sentinel web page only opens on the computer where Sentinel runs. In the new version you can open it
from your phone, another laptop or a colleague's computer.

To keep that safe:

- **Login required.** Each person has a username and password. Passwords are stored scrambled (hashed), never as
  plain text.
- **Two kinds of users.** An *admin* can see everything and press the fix buttons. A *viewer* can only look.
- **Encrypted connection (HTTPS).** The page uses an encrypted connection, so nobody on the same Wi-Fi can read
  it. Sentinel will refuse to open the page to the network without encryption unless you clearly say you accept
  the risk.
- **Too many wrong passwords** slows the person down, so passwords cannot be guessed quickly.

The page also gets a **machine list** that shows each machine with a green (online) or red (offline) mark, and a
machine column on every problem.

## 6. Machines on different networks

This is the hardest part. The steps above work easily when all machines are on the **same network**, for example
the same home Wi-Fi or the same office. But what if:

- your laptop is at home,
- one server is in the office,
- another server is in the cloud,
- and a test machine is at a friend's house?

Most home and office networks **do not let outside computers reach in**. The router blocks it, which is a good
thing for safety. So Sentinel cannot simply connect to "the machine at my friend's house".

Below are four ways to solve this, from best to least recommended.

### Option A: A private network across the internet (VPN). Recommended.

Install a small VPN program on your computer and on each machine. Common free choices are **Tailscale**,
**WireGuard** and **ZeroTier**.

How it works in simple terms: these programs join all your machines into **one private, encrypted network**, even
though they are in different places. Each machine gets a private address, for example *100.64.0.5*, that only
your own machines can reach. To Sentinel it looks as if every machine is in the same room.

- **Good:** nothing is opened to the public internet; it works behind home routers and mobile hotspots; it is
  easy to set up (Tailscale takes a few minutes); Sentinel needs **no changes**, because you just add the machine
  with its VPN address.
- **Bad:** you have to install the VPN program on every machine.

### Option B: A jump server (also called a bastion)

One machine that the internet *can* reach, such as a cloud server, acts as a **front door**. Sentinel logs in to
the front door first, and from there hops to the machines behind it.

Think of it like a building with one reception desk: you check in at reception, then go to the right office.

- **Good:** only one machine is open to the internet, and SSH supports this out of the box.
- **Bad:** you need at least one machine with a public address, and the hidden machines must be on the same
  network as the front door. That suits a company network, not machines spread across different homes.

Sentinel would support this with a simple setting for each machine: "reach this machine through the front door
*X*".

### Option C: The remote machine calls home (reverse tunnel)

When a machine is behind a router that blocks incoming connections, we turn it around: **the remote machine
connects out to Sentinel** and keeps that connection open. Routers almost always allow going *out*. Sentinel then
sends its commands back through that open line.

Think of it like a phone call: you cannot call your friend because they have no phone number, but they can call
you and keep the line open.

- **Good:** works through almost any router, and nothing needs to be opened on the remote side.
- **Bad:** your own computer must be reachable by the remote machine (it needs a public address or a VPN), and the
  line has to be kept alive and reconnected if it drops. This option is more fragile than A.

### Option D: Open the remote machine's SSH to the internet (port forwarding). Not recommended.

You tell the remote machine's router to let SSH connections in from the internet.

- **Good:** simple to understand.
- **Bad:** the machine is now visible to the whole internet, and attackers will start trying to log in within
  minutes. It is safe only with keys (no passwords), a changed port and extra protection, and many networks,
  such as mobile and some home internet providers, do not allow it at all.

### What we recommend

| Situation | Best choice |
|---|---|
| All machines on the same home or office network | Plain SSH (no extra setup) |
| Machines spread over homes, offices and the cloud | **Option A: VPN (Tailscale or WireGuard)** |
| A company network with one public server | Option B: jump server |
| A machine where you cannot install anything extra, behind a router | Option C: reverse tunnel |

For most developers, **Option A is the right answer**. It is the safest and the easiest, and DockerSentinel works
with it without any special code. Sentinel will support Option B with a small setting. Option C is a possible
later addition.

> Note: Tailscale, WireGuard and ZeroTier are separate programs, not part of DockerSentinel. Our guide would
> explain how to set them up; Sentinel itself does not install them.

### A future idea: a small helper on each machine

For very large setups (dozens of machines), a different design scales better: put a **small Sentinel helper** on
every machine. Each helper watches and fixes its own containers, then sends a short report to the control center
over a normal encrypted web connection. Because the helper only *sends* data out, it works across almost any
network without a VPN. This needs more work and Sentinel installed on every machine, so we keep it for later.

## 7. Safety rules (these do not change)

- **"Watch only" mode stays watch only.** If you start Sentinel with "do not recover", it never changes anything on
  any machine.
- **You can protect a single machine.** Any machine can be set to "watch only", for example a production server.
- **Only safe fixes happen automatically.** Restart, more memory, roll back to a working version, or retry a
  download. Anything that is a guess is only *suggested*, and you press the button yourself.
- **Your files are only changed when you press Apply**, and a backup is made first.
- **No passwords or secrets are saved.** SSH uses keys, and environment variable values are never stored, only a
  fingerprint of them.
- **A word of warning:** whoever can control Docker on a machine can control the whole machine. So the account
  Sentinel uses should be a dedicated one, and its SSH key must be kept safe.

## 8. The order we will build it in

1. **Machine list.** Add, remove, list and test machines.
2. **Remember the machine.** Every problem, fix and history entry also stores which machine it came from.
3. **Watch every machine.** Separate watching for each machine, with "offline" and "back online" alerts.
   *After this step, Sentinel can watch, explain and alert for remote machines.*
4. **Fix on remote machines.** The automatic safe fixes run on the right machine over SSH.
5. **Web page for other devices.** Login, admin and viewer roles, encryption and the machine list on the page.
6. **Different networks.** Jump server support and a setup guide for Tailscale and WireGuard.
7. **Building on a remote machine.** Use your project files here, but build and run them on a remote machine's
   Docker.

## 9. How we will check that it works

- Set up a second "machine" without buying anything: a virtual machine, or a container that acts like a separate
  computer.
- Add it to Sentinel and check the connection test passes.
- Start the demo apps that crash or run out of memory on it, and check that Sentinel spots the problem, fixes it on
  that machine and sends the alert here.
- Switch the machine off and check you get exactly one "offline" alert, that the other machines keep working, and
  that you get a "back" alert when it returns.
- Open the web page from a phone, log in as admin and as viewer, and check that the viewer cannot press fix
  buttons.
- Run in "watch only" mode and check that nothing on the remote machine changed.
- Repeat the test with a machine on a different network over Tailscale.
