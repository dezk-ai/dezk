# Full install of Dezk Community Edition on one host

If a published release supports your host, use the [guided quick install](../README.md#quick-install) to select your model and download the verified release.
Use this full guide to prepare the bundle yourself, build from source or manage an existing install.
[The architecture](community-architecture.md) gives the parts that the install starts.

This guide does not cover the commercial install of ADR 0234 or its upgrade, or a move to the commercial edition.
It does not cover a public web address or TLS for browsers outside the host.
It does not give a security guarantee: no external review of the open edition has occurred.
It does not cover a signature of the downloads.
It does not cover a build of the desktop guest image or the guest kernel: a build from source uses the published files.

## Requirements

- A fresh x86-64 host running Ubuntu 24.04 or 26.04 LTS.
  On Ubuntu 26.04, use a release whose installer lists 26.04 in its help.
  Release `2026.12.3.9` requires Ubuntu 24.04.
  Until a compatible release is published, [build a bundle from a source revision that supports Ubuntu 26.04](#build-a-bundle-from-source).
- KVM: the device `/dev/kvm`. On a virtual machine, nested virtualization must be on.
- The unified cgroup v2 hierarchy.
- At least 16 GiB of memory, 8 processors and 40 GiB of free disk space. The check used 24 GiB, 8 processors and 120 GiB.
- Access to the APT repositories configured on the host.
- A Community Edition bundle directory (see the next section).
- A model endpoint of your choice. The edition ships no model.

## The bundle

A Community Edition bundle holds everything that Dezk runs on the host.
The install fetches no Dezk runtime piece from the network.
Each dezk release publishes a ready bundle on the Releases page of the dezk repository that holds this guide (see [Get a bundle](#get-a-bundle)).
You can also build the bundle from the source of a release (see [Build a bundle from source](#build-a-bundle-from-source)).

The bundle holds these items:

- The release bundle files: `release.json`, `source.tar.gz`, `python.tar.gz`, `wheels.tar.gz`, `python-ft.tar.gz`, `wheels-ft.tar.gz`, `desktop.squashfs`, `vmlinux-6.18.44` and `operations.json`.
- `dezk_community_install.sh`, from the release source.
- `community/firecracker/`: the Firecracker 1.17.0 and jailer binaries from the GitHub release archive. The builder checks the archive digest and the binary digests against the release pins.
- `community/smoke/`: the diagnostic guest root and kernel from the public Firecracker CI bucket, checked against the release pins.
- `community/debs/`: the PostgreSQL 18 packages for Ubuntu 24.04 amd64 that only the PostgreSQL apt repository has, checked against the SHA-256 in the repository index.
  On Ubuntu 26.04, APT selects the PostgreSQL 18 server and client from the sources configured on the host.
- `community.json`: the digest of `release.json`, and the size, SHA-256 and source address of each file in `community/`.

## Get a bundle

Each Dezk release publishes these downloads on [GitHub Releases](https://github.com/dezk-ai/dezk/releases) with their SHA-256 digests.
You can download them without a GitHub account:

- The Community bundle archive `dezk-community-<version>.tar.gz`, without the two images below and without `community/smoke/`.
- The desktop guest image `desktop.squashfs` that the release pins. It carries Chromium and does not carry Chrome.
- The guest kernel `vmlinux-6.18.44` that the release pins.
- The bundle manifest `community.json`.
- The CycloneDX package list `desktop.cdx.json` of `desktop.squashfs`.
- `SOURCE-OFFER.txt`, which tells where to get the source of the GPL and LGPL programs of the release.
- The checksum list `SHA256SUMS` for all published files.

This guide writes `<release page>` for the page of one release on that Releases page.
The release page lists the files of the release and their digests.
It also gives the SHA-256 digest of the bundle's `community.json`.

1. Download `dezk-community-<version>.tar.gz`, `desktop.squashfs`, `vmlinux-6.18.44` and `SHA256SUMS` from `<release page>` into one directory.
2. Verify the downloads against `SHA256SUMS`:

   ```sh
   sha256sum --ignore-missing -c SHA256SUMS
   ```

3. Extract the archive, which creates `dezk-community-<version>`:

   ```sh
   tar -xzf dezk-community-<version>.tar.gz
   ```

   The extracted directory holds the items of [The bundle](#the-bundle) except the two images and `community/smoke/`.
4. Move the two images into the extracted directory:

   ```sh
   mv desktop.squashfs vmlinux-6.18.44 dezk-community-<version>/
   ```

5. Download the two diagnostic files of `community/smoke/` from the public Firecracker CI bucket.
   The release does not distribute them; `community.json` names the address of each:

   ```sh
   cd dezk-community-<version>
   mkdir -p community/smoke
   python3 -c 'import json; [print(e["source"], n) for n, e in json.load(open("community.json"))["files"].items() if n.startswith("community/smoke/")]' |
     while read -r url name; do curl -fsSL --proto '=https' -o "$name" "$url"; done
   cd ..
   ```

   The install script checks each file against `community.json` and the release pins.
6. Calculate the digest of `community.json`:

   ```sh
   sha256sum dezk-community-<version>/community.json
   ```

7. Compare the digest with the `community.json` digest on the release page.
   If the two digests are different, do not use the bundle.
8. Copy the directory to the host, and install with the same digest in `--manifest-sha256` (see [The command](#the-command)).

The install script calculates the digest of `community.json` again and compares it with `--manifest-sha256`.
Then it verifies each file of the bundle.
A digest check shows only that the files are the files that the release page names.
It is not a signature, and it does not show who wrote the release page.

### Source offer

Each image release publishes `SOURCE-OFFER.txt` and `desktop.cdx.json` beside the images on `<release page>`.
`SOURCE-OFFER.txt` tells, next to the downloads, where to get the Corresponding Source of each program of the release.
For the Ubuntu and Debian packages of `desktop.squashfs`, it names the source package of each.
For Chromium, it names each Debian package, its SHA-256 digest and its Debian source package.
For the programs that the image build compiles or installs without dpkg, such as sfwbar, the Hermes runtime and its Python packages, uv and the Node.js packages of the document runtime, it names the licence and the source of each.
It also holds a written three-year offer from the copyright holder named in `NOTICE`, with a contact address.
The maintainers publish each release with a tool of their own; this guide does not cover how.
This section is release documentation, not legal advice.

## Build a bundle from source

You can build the bundle of a release yourself, from the dezk repository.
The build uses the guest image and the kernel that the release publishes; it does not build them.
Build as a normal user, not as root.
The build has two steps: `scripts/release_bundle.py build` writes a release bundle, and `scripts/dezk_community_bundle.py` adds the Community pieces to it.
The examples use the folder `$HOME/dezk-build`.

### What the build needs

- A Linux host on x86_64 with `git`, `npm`, `curl` and Python 3.14.
- Docker that your user can run. The build makes the content service wheels in the Ubuntu 24.04 container image that `CONTENT_BUILD_IMAGE` in `scripts/release_bundle.py` pins.
- Access to the network over HTTPS: the npm registry, the Python package index, Docker Hub, the Ubuntu and PostgreSQL apt repositories, GitHub and the public Firecracker CI bucket.
- A clone of the dezk repository that holds the release commit.
- A Python 3.14 virtual environment of the repository, with the project installed.
  The builder runs `pip wheel` with its own interpreter, and it imports the release source to write `operations.json`.

  ```sh
  cd dezk
  python3.14 -m venv .venv
  .venv/bin/pip install -e .
  ```

### The portable CPython 3.14.7 tree

`--python-tree` is a portable CPython 3.14.7 tree from python-build-standalone.
The builder checks that the folder has the name `cpython-3.14.7-linux-x86_64-gnu`.
The input is the `uv` install of the `install_only_stripped` archive of the python-build-standalone release `20260901`.
`uv` changes the sysconfig data of the tree and adds the files `BUILD` and `lib/python3.14/EXTERNALLY-MANAGED`.
The builder makes a copy of that tree.
It changes the sysconfig data in the copy so that Python calculates the installation paths when it starts.
The builder checks the copy against `PYTHON_TREE_SHA` in `scripts/release_bundle.py`, then checks that its interpreter gives `Python 3.14.7`.
This digest is the SHA-256 of a list of the tree: each folder, each link and its target, and each file with its executable bit and its SHA-256.
The list and both Python archives omit the `__pycache__` folders.
A tree that you extract from the archive with `tar` has a different digest, and the builder refuses it.
Install the tree with `uv`, and make sure that its `BUILD` file gives `20260901`:

```sh
mkdir -p "$HOME/dezk-build/python"
uv python install --install-dir "$HOME/dezk-build/python" 3.14.7
cat "$HOME/dezk-build/python/cpython-3.14.7-linux-x86_64-gnu/BUILD"
```

A different `uv` version can install a different build of 3.14.7 or change the tree in a different way.
Then the builder refuses the tree.
This guide does not give a `uv` version.

### The free-threaded CPython 3.14.7 archive

`--python-ft-archive` is the python-build-standalone archive `cpython-3.14.7+20260901-x86_64-unknown-linux-gnu-freethreaded-install_only_stripped.tar.gz`.
The builder refuses an archive whose SHA-256 is not `PYTHON_FT_ARCHIVE_SHA` in `scripts/release_bundle.py`.
It also refuses an interpreter that is not 3.14.7 or that has the GIL on.

```sh
cd "$HOME/dezk-build/python"
curl -fL -o cpython-3.14.7+20260901-x86_64-unknown-linux-gnu-freethreaded-install_only_stripped.tar.gz \
  'https://github.com/astral-sh/python-build-standalone/releases/download/20260901/cpython-3.14.7%2B20260901-x86_64-unknown-linux-gnu-freethreaded-install_only_stripped.tar.gz'
sha256sum cpython-3.14.7+20260901-x86_64-unknown-linux-gnu-freethreaded-install_only_stripped.tar.gz
```

The option is optional in the builder.
Without it, the release has no `python-ft.tar.gz` and no `wheels-ft.tar.gz`, as a published release has.
This guide does not cover a bundle without them.

### The guest image and the kernel

Download `desktop.squashfs` and `vmlinux-6.18.44` from `<release page>` of the release that you build, into `$HOME/dezk-build/images`.
They must match the pins of the release commit: `COMMUNITY_ROOT_SHA` and `KERNEL_SHA` in `workspaces/desktop_provider.py`.
The Community Edition boots only the Community root image (docs/editions.md amendment of 2026-11-25).
Compare the pins with the digests of the files:

```sh
git -C dezk show <commit>:workspaces/desktop_provider.py | grep -E '^ +(COMMUNITY_ROOT|KERNEL)_SHA = '
sha256sum "$HOME/dezk-build/images/desktop.squashfs" "$HOME/dezk-build/images/vmlinux-6.18.44"
```

The digest of `desktop.squashfs` must be `COMMUNITY_ROOT_SHA`, and the digest of `vmlinux-6.18.44` must be `KERNEL_SHA`.
The builder does the same check, and it stops when a digest is different.

### Build the release bundle

Run the builder from the repository folder:

```sh
.venv/bin/python -I -B scripts/release_bundle.py build \
  --repo . \
  --commit <commit> \
  --python-tree "$HOME/dezk-build/python/cpython-3.14.7-linux-x86_64-gnu" \
  --python-ft-archive "$HOME/dezk-build/python/cpython-3.14.7+20260901-x86_64-unknown-linux-gnu-freethreaded-install_only_stripped.tar.gz" \
  --guest-image "$HOME/dezk-build/images/desktop.squashfs" \
  --kernel "$HOME/dezk-build/images/vmlinux-6.18.44" \
  --output "$HOME/dezk-build/release-<commit>"
```

- `--repo` is the git repository that holds the commit. The builder fetches the commit into a new temporary clone, so a change that is not committed is not in the build.
- `--commit` is the full release commit: 40 lower-case hexadecimal characters.
- `--output` is a new folder. The builder refuses a folder that exists. Its parent folder must exist.
- `--version-registry FILE` gives the build a version from FILE in place of the default registry. Without `--version-registry`, the builder uses `~/.local/state/agent-platform/release-versions.json`.
- The environment variable `DEZK_APT_MIRROR` can name an Ubuntu mirror for the container build. apt still checks each package against the signed index.
- `--seed-scan FILE` gives a scan of the platform skill seeds of this commit, from `scripts/seed_scan.py`. Without it, the builder runs `scripts/seed_scan.py` of the release itself.

The seed scan uses the pinned Hermes skill scanner and its Python.
It looks for the scanner in this order: the folder in `SKILL_HUB_ROOT`; then the folder above the `SKILL_HUB_SOURCE` that `/etc/agent-platform/skill-hub.env` names.
The scan root on a Community host is the hub copy that one of these settings names.
It uses the Python in `SKILL_HUB_PYTHON`, then the one that `/etc/agent-platform/skill-hub.env` names, then `/usr/bin/python3.13`.
The builder puts the result in the release source as `seed-scan.json`, and the release manifest covers it.
An install publishes a platform skill seed only when the scan gives the digest of its files and the verdict `safe`.
A build host with no scanner stops the build, and the message names each folder that the scan tried.
A failed scan also stops the build.
There is no option to build a release with no seed scan, because an install of that release holds no platform skill.
The scan is an application guard, not a security boundary.

The builder writes the SHA-256 of `release.json` to standard output, and the version to standard error.

### Make the Community bundle

Then add the Community pieces to the release bundle, as a normal user:

```sh
python3 scripts/dezk_community_bundle.py "$HOME/dezk-build/release-<commit>" "$HOME/dezk-build/community-<commit>"
```

The second folder must not exist.
The builder fetches the pieces of `community/` over HTTPS and checks each one, as [The bundle](#the-bundle) says.
The install does not fetch them.
The builder writes a line of JSON with the folder and `community_sha256`, the digest of `community.json`.
Give that digest in `--manifest-sha256` when you install the bundle.

## The command

Copy the bundle directory to the host.
This example uses a model you already have in Ollama.
Set the values to the published manifest digest, your administrator email and a name from `ollama list`.

```bash
read -rp 'Published community.json SHA-256: ' manifest_sha256
read -rp 'Administrator email: ' admin_email
read -rp 'Installed Ollama model name: ' model
sudo bundle/dezk_community_install.sh bundle \
  --manifest-sha256 "$manifest_sha256" --admin-email "$admin_email" \
  --model-kind ollama --model-base-url http://127.0.0.1:11434 --model "$model"
```

Give `--admin-email` with the email address of the first company administrator.
Give `--company-name` with the name of the company (default `My company`).
A new install needs `--admin-email`.
`--synthetic-member` makes a check world in its place: the synthetic member with a generated password and no administrator (see the open-turn check below).

Give `--manifest-sha256` with the SHA-256 digest of the `community.json` that the publisher gives you.
`community.json` holds the digest of `release.json` and the size and digest of each file in `community/`.
`release.json` holds the size and digest of each release bundle file.
So this one digest covers each file that the two manifests name.
It does not cover `dezk_community_install.sh`, because you run that script before it checks a digest.
Check the script before you run it: check the archive that holds it against the published `SHA256SUMS`, as [Get a bundle](#get-a-bundle) says.
This check finds a damaged or incomplete download.
It does not find a release page that someone changed, because `SHA256SUMS` comes from the same page.
If the release tag of the source has a signature that you can verify, you can also compare the script with `scripts/dezk_community_install.sh` at that tag.

### Quick setup checks

The guided quick install runs `scripts/dezk_quick_setup.sh`.
`https://dezk.ai/community/quick-setup/install.sh` serves a copy of that file from the pinned Community release.
The quick setup checks these items before it runs the installer:

- The model catalog: Ollama lists the model, or the server lists the exact model ID.
- The bundle archive, `desktop.squashfs` and `vmlinux-6.18.44` against `SHA256SUMS` of the release page.
- The bundle's `community.json` against the same `SHA256SUMS`.

The digests come from `SHA256SUMS` on the same release page, over HTTPS to `github.com`.
So the check finds a damaged or incomplete download.
It does not find a release page that someone changed.
The quick setup gives no `--manifest-sha256`, because a digest from the same download would compare `community.json` with itself.
The installer then checks each file that `community.json` and `release.json` name, before it changes the host.
For a digest that does not come from the release page, use the full steps in [Get a bundle](#get-a-bundle) and give `--manifest-sha256` yourself.
The quick setup reads an API key without echo and gives it to the installer only in a file that only root can read.
It does not put the key on a command line.
Without `--manifest-sha256`, the script trusts the bundle that you copied, and it prints the digest that it verified.

Before it changes the host, the script copies each file that `community.json` and `release.json` name into a new folder under `/var/lib/dezk/bundles` that only root can read.
Before the copy, it checks that the folder has free space for all the files that the manifests name.
It verifies each copy: a regular file, reached with no link, with the size and the digest of its manifest.
It copies no more than the size in the manifest and one byte.
It stops at the first difference, before a package or host change.
A file that the manifests do not name is not copied, and a release file that the script does not know stops it.
After this check, the script uses only the copy, and it removes the copy when it exits.
The copy needs free disk space for one more bundle while the script runs.

The script also checks all the options, the model key and the install on the host before the first package or host change.
For another model server, set `--model-kind` to `ollama`, `llama-server`, `openai` or `anthropic` and give its base URL and exact model ID.
Use `openai` for an OpenAI-compatible API.
For Anthropic, use `https://api.anthropic.com`.
For an API that requires a key, add `--model-key-env NAME` and supply the key as described below.
Give the key with `--model-key-file PATH`, or in the environment variable NAME.
We recommend `--model-key-file`.
For the variable, set NAME in your shell and run `sudo --preserve-env=NAME`.
Do not write `sudo NAME=value` on the command line, because other users of the host can see a command line in the process list.
NAME must not be a variable that the script or its commands use, such as `PATH`; the script refuses such a name.
The script removes the variable NAME from its environment, so that only the world install gets the key, not apt or another command.
The key file must be a root-owned regular file with mode 0600.
Each folder above it must be a root-owned folder that only root can write, for example `/root`.
The script reads the key file without following a link, and it records which file it read.
It deletes the file only after the world install succeeds, and only if the name still gives the same file.
When the install stops before that, the file stays.
Give `--loopback-model` for the Ollama endpoint at `127.0.0.1:11434` with the model `qwen3.8:27b-mtp-q4_K_M`.
Give `--port` to change the web port (default 18443), and `--memory-reserve-gib` to change the host memory that computers never take (default 4).
An install keeps these two values; the script does not change them on an installed host.

### How many computers a host holds

The Community Edition charges each computer its declared memory (docs/editions.md decision 2e). A small computer declares 4 GiB.
The guest memory budget is the host memory minus the reserve, divided by 1.125 for the host overhead, in whole GiB.
Examples with the default reserve: a host with 24 GiB of memory runs 4 small computers at the same time, and a host with 32 GiB runs 5.
More members can have a computer than run at the same time. An idle computer stops after 60 minutes, and it starts again from its disk at the next turn.
When the budget has no space for one more small computer, an idle computer stops after 60 seconds, so that a waiting turn can start.
The Community Edition does not rest a computer, measure its memory use or share its system image. The commercial edition does, and it runs about twice as many computers on the same host.

### Run the script again

Before it changes the host, the script finds what the host holds:

- No install: the script installs the bundle.
  If an earlier run stopped before the open world existed, the script continues from the steps that the earlier run did.
- An install that serves the release of the bundle: the script continues the install.
  Use this, for example, after a failed service start.
  The release that serves must have the same release manifest as the bundle; if not, the script stops with no change.
  It keeps the installed port and memory reserve.
  It stops if you give a different port, memory reserve, or browser address.
  It does not use `--admin-email`, `--company-name` or a model option, because the world exists, and it does not read or delete a key file.
- An install that serves a different release: the script stops with no change and tells you to use `--upgrade` (see [Upgrade an install](#upgrade-an-install)).
  A run without `--upgrade` never changes the release that serves.
- An incomplete install, for example `/etc/dezk/community.env` without the open world, or the reverse: the script stops with no change.
  It does not repair the install.
  When the host holds no data to keep, the message tells which files and database to remove before a new install.
- An earlier upgrade that did not finish: the script stops with no change, also with `--upgrade`.
  [When an upgrade fails](#when-an-upgrade-fails) tells what to do.

Each run of the script holds the host lock `/run/dezk-community/upgrade.lock` from before its first change until it ends.
A second run of the script on the same host stops with no change while the first run holds the lock.

## What the script installs

1. The Ubuntu base packages from the APT sources configured on the host: `nftables`, `iproute2`, `cryptsetup`, `squashfs-tools`, `e2fsprogs`, `ca-certificates`, `openssl`, `acl`, `sudo`, `procps` and `python3`, and the Ubuntu packages that PostgreSQL needs.
2. On Ubuntu 24.04, PostgreSQL 18 comes from the verified files in `community/debs/`.
   On Ubuntu 26.04, APT selects PostgreSQL 18 from the host's configured sources using its package priorities.
   APT can select PGDG packages if the PostgreSQL apt repository is configured and has the preferred versions.
   The installer adds no apt repository or key.
   It stops if an apt step changes the apt sources.
3. The system accounts `postgres` (uid 600) and `agent-platform-model` (uid 601), and the host model gate `/var/lib/agent-platform-local-model/host.db`.
4. The host settings: IPv4 forwarding, a `needrestart` rule that does not restart the database or the service, and, on a virtual machine only, transparent huge pages set to `always`.
5. The release, staged by the release's own stager under `/var/lib/dezk/runtime/releases/<commit>`: the source, the portable CPython 3.14 and the free-threaded CPython, the virtual environments from the bundle's wheels with no index, the desktop guest image and kernel, and the noVNC browser client.
6. Firecracker 1.17.0 and its jailer from the bundle, checked against the release pins, in `/usr/local/lib/firecracker/v1.17.0`.
7. The diagnostic guest root and kernel from the bundle, checked against the release pins, in `/var/lib/dezk/runtime/artifacts/firecracker-smoke`.
8. A PostgreSQL cluster `18/dezk` that listens only on `127.0.0.1:55432`, with TLS from a private certificate authority. The authority key is in `/root/dezk-community-private`. The certificate authority file is `/etc/dezk/pg-ca.crt`.
9. The operator login `dezk_operator` (create databases and roles, not a superuser), and its profile `/root/dezk-community-private/operator-postgresql.json` (mode 0600 in a 0700 directory).
10. The open world in `/var/lib/agent-platform/state/community`, made by `scripts/dezk_open.py install` with the database `dezk_community`.
    Then `scripts/dezk_open.py release-skills` publishes each platform skill seed that the seed scan of the release passed, with the install operator account `community-install`. Its log is `/root/dezk-community-private/skills-<commit>.log`.
11. The unit `dezk-community.service`, enabled at boot. It runs `scripts/dezk_open.py start` of the release that `/etc/dezk/community.env` names, with a new run root under `/var/lib/dezk/run` at each start, and removes the run roots of earlier starts.
12. One company with the name of `--company-name`, on sign-in with a password and an authenticator app. Its first administrator is the company owner, with the email of `--admin-email`, a computer and no password. The install makes no other member and no member password.
13. The timer `dezk-community-expiry.timer` and its unit `dezk-community-expiry.service`, which delete the records that are older than their retention period and the records of the deleted members once each day, as [Record expiry](#record-expiry) says.

The runtime uses only the portable CPython of the bundle, except one browser fixture helper that runs under the Ubuntu `python3`.
The Ubuntu `python3` runs only the stager and small file steps.

## After the install

The web interface listens on `https://127.0.0.1:18443/` with a certificate of the world.
Open the setup link that the installer prints.

### Use an HTTPS address from another computer

Choose the HTTPS address during the first install.
After installation, you cannot add or change this address by running the installer again, upgrading, or requesting a new setup link.
If you installed without an HTTPS address, use the SSH tunnel below.

Check the help for the installer in your release.
If it lists `--public-origin`, Quick Setup asks for the HTTPS address of your existing reverse proxy.
If the option is absent, use the SSH tunnel below.
For a manual install, add `--public-origin https://dezk.example.com` to the install command.
Use a lowercase hostname and omit the path.
The installer saves this address and uses it for the setup link and for a reissued link.

Configure the proxy to forward requests and WebSocket upgrades to `https://127.0.0.1:18443` on the Dezk host.
If you changed `--port`, use that port.
Preserve the browser-facing Host header.
Use a certificate that the browser trusts at the proxy.
To verify the upstream certificate, configure the proxy to trust the Dezk CA at `/var/lib/agent-platform/state/community/ca.pem`.

An event trigger of an agent has an address under `/chat/hooks/`.
Another service can reach it only through this proxy; the installer opens no port for it.
These requests need no sign-in: Dezk accepts an event only with a valid signature of the trigger's secret.
If no outside service must start an agent, do not forward `/chat/hooks/`.
All senders share one rate limit, because the proxy hides their addresses.
To give each sender its own, set `DEZK_TRUSTED_CLIENT_ADDRESS_HEADER=X-Dezk-Real-IP` in the environment of the service, and let the proxy replace that header with the address of the sender.

If you have no HTTPS address, open an SSH tunnel from the computer where you use the browser.
For example, run `ssh -N -L 18443:127.0.0.1:18443 user@host` and open the printed local setup link.
Keep the command running while you use Dezk.

### Service operation
The service writes its log to the journal with the identifier `dezk-community`: `journalctl -t dezk-community`.
The service runs the world until the service stops; it does not restart the world at a fixed time.
The daily timer of [Record expiry](#record-expiry) deletes old records; it does not restart the world.

### The public pages

The install can show three short public pages: `/about/`, `/privacy/` and `/terms/`.
Their text is neutral: it tells a visitor to ask the operator of the install for its terms of service and its privacy policy.
When the pages are on, the sign-in page shows links to them in its footer.
After the install the pages are off, and each of them answers 404.

To turn the pages on, set `DEZK_PUBLIC_PAGES=1` in the environment of the service.
The install does not read the former name `AGENT_PLATFORM_PUBLIC_PAGES`. A drop-in that sets only that name logs one line at the start; rename the setting to `DEZK_PUBLIC_PAGES`.
Open a drop-in file of the unit:

```sh
sudo systemctl edit dezk-community.service
```

Add these lines, and save the file:

```ini
[Service]
Environment=DEZK_PUBLIC_PAGES=1
```

Then restart the service:

```sh
sudo systemctl restart dezk-community.service
```

The drop-in file is in `/etc/systemd/system/dezk-community.service.d/`, and an upgrade does not change it.
Only the value `1` turns the pages on.
To turn the pages off, remove the line and restart the service.
The pages show no member data and set no cookie.
This guide does not cover a change of the text of the pages.

## The first administrator

At the end, the script prints the set-up link of the first administrator one time.
The link is the only way to the account, so treat it as a password: give it only to the administrator.
The link works once, for 24 hours.
The database keeps only the SHA-256 digest of its secret, and the script writes the link to no log.
The administrator opens the link, chooses a password, and then sets up an authenticator app with the code or key that the page shows.
There are no recovery codes.
After that, the administrator signs in with the email address, the password and a code from the app.
A used or expired link opens no page.

If the link expires before the administrator uses it, run the script again on the host with only `--reissue-admin-link`:

```sh
sudo bundle/dezk_community_install.sh --reissue-admin-link
```

It restarts the service and prints a new link, and the earlier links stop working.
Use the script of the bundle that the host has installed.
The script of an earlier bundle can wait for a ready line that the installed release does not print, and then it stops after 15 minutes with no link.
It refuses when the administrator has set a password.
If the administrator loses the authenticator, another administrator of the company resets it on the People page.
An administrator who is alone runs the script again on the host with only `--reset-admin-authenticator`:

```sh
sudo bundle/dezk_community_install.sh --reset-admin-authenticator
```

It restarts the service, removes the authenticator of the first administrator and ends their sessions.
The administrator then signs in with the password and sets up an authenticator app again.
Root on the host can do this, so protect root access as you protect the account.
This guide does not cover a lost password on an install without a mail server.

The administrator adds members on the People page: Invite a person, with the member's email address.
The page shows a private link one time; it works once, for 24 hours.
Give it to the member, who chooses a password and sets up an authenticator app in the same way.
An install without a mail server (`DEZK_EMAIL_HOST`) sends no email: the administrator gives each link to its member.

A member whose group may share apps ("Share apps that agents build at public links") can publish an app, a page or a file for anyone with the link (docs/editions.md decision 2f).
The open edition has no company control of public links: the Security page does not show `public_links` or `public_app_wake`.
To stop public links, remove the sharing capability from a group, or turn apps or page publishing off.
That also stops sharing with the company.
A visit to a public app does not start a stopped computer, so the app is not available while the computer of its owner is stopped.
A public link stops working 7 days after it became public.
After that, the link opens no page, as a link that does not exist.
A public app, page or file then opens only for its owner, and its owner sees it as "Only you" in Shared.
To give a link 7 more days, the owner makes it public again ("Anyone with the link").
The publication cycle makes an expired public app open only for its owner within about 5 seconds.
A public link that exists before the upgrade to this release stops working 7 days after the upgrade.
The link expiry is an application guard, not a security boundary.

An administrator has the Admin assistant, as an agent on the administrator's computer (docs/editions.md decision 1).
It uses the model that the company registered under Admin, Models.
The open edition keeps no audit record of its rounds.
Its routines run on their schedule, in the web worker process, as in the commercial edition.
The open edition has no assistant for audit records, no administrator API keys and no MCP endpoint for administration.

## Operator commands

The Community Edition has no operator web site (docs/editions.md, amendment of 2026-11-24).
An operator acts only with management commands on the host.
Each command that makes a change requires the operator account and a reason.
The Community Edition has no operator log that you can read, so keep your own record of each command.
The install's own operator account is `community-install`, a staff account that is not a member of the company.
The company slug is the company name in lower case, with each run of other characters changed to one hyphen.

Run each command as root with `dezk-manage`:

```sh
sudo dezk-manage COMMAND ARGUMENTS
```

The installer puts `dezk-manage` at `/usr/local/sbin/dezk-manage`, and each upgrade replaces it with the file of the new release.
`dezk-manage` reads `/etc/dezk/community.env`.
It runs `manage.py` of the release that this file names, with the open edition and the control-plane database profile of the world.
It gives the command and its arguments to `manage.py` unchanged.
It refuses to run when the host has no Community Edition install.

The service can run while you use these commands.
Root reads the database profile, which is a private file of root.

The commands:

- `company_lock SLUG lock --operator community-install --reason TEXT` ends the access of every member; `company_lock SLUG unlock --operator community-install --reason TEXT` gives it back.
- `establish_company_owner COMPANY_ID --membership ID --expected-role-revision N --operator community-install --reason TEXT --verification-reference TEXT --confirm-verified-representative` makes a verified active member the company owner when the company has no active owner.
- `set_sign_in_policy SLUG POLICY --operator community-install --reason TEXT` sets the sign-in policy of the company.
  In the Community Edition, the command accepts only the policy `password_allowed`.
- `seed_operations_policy --company SLUG --operator community-install --reason TEXT` saves the default operations profile for a company that has none.
- `retire_computer plan|apply --tenant ID --subject ID --workspace ID --operator community-install [--reason TEXT]` shows or does the retirement of one stopped computer; `apply` requires `--reason TEXT` and deletes its files.

To give the first administrator a new set-up link, use `sudo bundle/dezk_community_install.sh --reissue-admin-link`, as [The first administrator](#the-first-administrator) says.

This section does not cover these operator actions, because the Community Edition has no command for them yet:

- A reset of a member's authenticator by an operator. A company administrator resets it on the People page.
- The publication of a company statement.
- The kill switch that suspends a workspace.

These commands are application guards on an operator path; the host root account is the operating-system control.

## Record expiry

The open edition deletes conversation records after the retention period of the company (docs/editions.md decision 1).
The period is the newest period that an administrator sets on the retention card, from 90 to 3650 days.
A company without a period has 90 days.
An Admin assistant conversation keeps 30 days.

The timer `dezk-community-expiry.timer` starts `dezk-community-expiry.service` each day between 03:15 and 03:45 host time.
The unit runs `scripts/dezk_open.py expire` of the release that `/etc/dezk/community.env` names.
It runs only while `dezk-community.service` runs, and it stops when that service stops, so an upgrade never runs at the same time.
A lock file, `/var/lib/agent-platform/state/community/operator/open-expiry.lock`, keeps a second run out.
A second run stops at once with exit status 75.

Each run does these steps for each company:

1. It deletes the finished and the unfinished turns that are older than the period, with their attached file keys, their usage rows and their activity rows.
2. It deletes the routines that ended before the period, with their prompts, and it forgets the links of a routine to the turns that are older than the period. A routine that can still run keeps its prompt.
3. It erases each deleted member whose computer is gone. It deletes all of the member's turns, with their attached file keys, their usage rows and their activity rows; the age of a turn has no effect. Then it deletes the member's notes, routines, skill selections and room routine prompts, and it removes the names, instructions and tools of the member's agents. It reads at most 8 deleted members of the company in one run, oldest deletion first.
4. It removes the spool files of the attachments whose keys steps 1 and 3 deleted.
5. It forgets the marks of Admin assistant conversations that hold no turn.

The open edition places no holds.
An open install refuses to start on a database with a placed hold, and the expiry runs only while the install runs.
Each step reads at most 256 pages of 128 rows in one run.
When a step stops at this limit, the line says `more=yes`, and the next run continues.
When all of these records of a deleted member are gone, the run marks the member as erased, and a later run does not read the member again.
A member whose erase stops at the limit or fails is not marked; the other steps of the company continue, and the next run tries the member again.
The open erase does not retire the member's conversation key.
The key file stays in the local key folder ([decision 4 of the editions](editions.md#decision-4)), so a database copy from before the erase, such as an upgrade capture, stays readable with that folder.
The open edition has no other wait for a deleted member: the member's computer is freed after the deletion, and the next run erases the member.

The open edition keeps no audit record of the expiry.
Each run writes one line for each company to the journal, with the counts:

```sh
journalctl -t dezk-community-expiry
```

A line has this form: `Open expiry: tenant=<id> days=90 turns=3 unfinished=0 schedules=1 schedule_links=2 members_erased=1 members_left=0 member_turns=4 attachment_files=1 marks=0 more=no`.
`members_erased` counts the members whose records are all gone, `members_left` the members that the next run tries again, and `member_turns` the turns of deleted members that the run deleted.
When the run erased a member, a last line `Open expiry: members marked erased=1` follows.
A line `Open expiry stopped: tenant=<id> reason=<name>` says that the run stopped for that company.
The next run tries again.

To run the expiry once at another time, start the unit: `sudo systemctl start dezk-community-expiry.service`.
A deletion is permanent.
The open edition has no backup and no restore.

The expiry does not cover the computers, their files, the erase of a company, room turns, or the control-plane records, which other passes remove.
The expiry is an application guard in a root maintenance process, not a security boundary.

## The open-turn check

To check one agent turn in a check world (an install with `--synthetic-member`), run the open-turn check against the running world:

```sh
cd /var/lib/dezk/runtime/releases/<commit>/source
sudo .venv/bin/python -I -B scripts/qualify_open_edition_turn.py --existing-root "$(cat /run/dezk-community/run-root)"
```

The check passes when the turn completes, the answer is the kernel of the computer and not of the host, and no audit, custody, KMS or backup process runs in the world of that run root.
The check reads only the processes of that world.
Its report gives the process ID and the service name of each such process, and no command line.
The check signs in as the synthetic member, so it refuses an install with a first administrator, which has no such member.

## Public skills

The installer stages the Public Skills runtime from the pinned Hermes files in the release.
The staged release check compares those files with the digest recorded during extraction.
A connected install searches the public hub when a member types a query in Skills > Public.
An administrator can turn Public Skills off for the company.

## The release checkout

The release checkout (ADR 0268) runs a short list of checks through the product of a running install, as a member of a test company.
Run it after an install or an upgrade, from any computer that can open the install's address.
Each check reads its result from the product's own records; a model's words are not evidence that a tool ran.

The checks are `chat`, `rooms`, `room_routine`, `routines`, `files`, `skills`, `catalog`, `workflows`, `mcp` and `admin`.
The `mcp` check approves one call of a connector tool, and the `admin` check denies one call and finds that it did not run.
These two checks call a third-party server, so they run only when you give `--public-mcp-check`.
Without this option, the report gives the two checks as `skipped`, and the run can still pass.

With `--public-mcp-check`, each of the two checks does these steps:

1. It adds the temporary company connector `checkout-wiki` for everyone, to the public MCP server `https://mcp.deepwiki.com/mcp`, which needs no sign-in and no key.
2. It discovers the tools of the server; discovery gives each tool the write class, so each call waits for the member's approval.
3. The agent calls `mcp.deepwiki.com` one time with a fixed public query, the page list of the public repository `modelcontextprotocol/python-sdk`, through the connector route of the host and its usual egress rules.
4. It removes the connector again, also when the check fails.

The report gives the server and says that the checkout added and removed the connector.
If a connector `checkout-wiki` is in place before the run, the checkout uses it and does not remove it.
The checkout can add the connector only when the test member is an administrator.
For a test member that is not an administrator, an administrator adds the connector first.
The install must reach the internet for these two checks.

Prepare it once, in a clone of the dezk repository at the commit of the release:

```sh
python3.14 -m venv .venv
.venv/bin/pip install -e '.[desktop-test]'
.venv/bin/python -m playwright install chromium
```

Write the test member to an access file with mode 600: `origin`, `username` and `password`, and `totp_secret` when the company uses an authenticator app.
Then run the checkout:

```sh
.venv/bin/python -I scripts/release_checkout.py --access checkout.json --report checkout-report.json
```

Add `--public-mcp-check` to also run the `mcp` and `admin` checks.

For release qualification, add `--public-skills-check` to check the Public filter in Skills.
The checkout sends the fixed query `google` through the same search route as the Public filter.
The `skills` check fails if the hub is off, is unavailable, or returns no named results.
This search does not install a skill.

Add `--public-skill-install-check` to verify installation of the community `googleworkspace/cli` skill `gws-gmail-read`.
Use a disposable test computer where that skill is absent and public skill installation is enabled for its company.
The checkout selects the exact `googleworkspace/cli` publisher and requests the install.
It matches the scanner receipt to the recorded call and reads the installed skill file from the computer.
The skill stays on the disposable computer.
The checkout does not connect to Gmail or use the skill.

It prints one line for each check, the release that the About box shows, and `PASS` or `FAIL`.
The report file holds the same results.
The checkout makes the agents Checkout one and Checkout two the first time, and it keeps them.
It approves one card in its own conversation.
Use a test company only; the checkout uses no customer data.

The checkout is a process check of one install.
It is not a qualification, a load test or a security test.

## Upgrade an install

Copy the bundle of the new release to the host.
Then run the install script of the new bundle with `--upgrade`, as root:

```sh
sudo bundle/dezk_community_install.sh bundle --upgrade --manifest-sha256 <community.json SHA-256>
```

The upgrade keeps the port, the memory reserve, the model endpoints and the data of the install.
Do not give a model option with `--upgrade`.
The upgrade does not change the PostgreSQL packages, and it adds no apt package.

Run the upgrade in `tmux` or as a transient systemd service, so that a closed terminal or a lost SSH connection does not stop it.
For example:

```sh
sudo systemd-run --unit=dezk-community-upgrade --collect \
  "$PWD/bundle/dezk_community_install.sh" "$PWD/bundle" --upgrade --manifest-sha256 <community.json SHA-256>
sudo journalctl -fu dezk-community-upgrade
```

A stop signal (Ctrl-C, `SIGTERM` or `SIGHUP`) before activation starts the rollback, and the rollback ignores further stop signals.
After the upgrade records activation, the new release continues to serve.
`SIGKILL` and a power loss stop the upgrade with no rollback.

The script does these steps:

1. It takes the host lock, and then it copies and verifies the bundle, as the install does.
   A difference stops the upgrade before a package or host change.
   A host with no complete install also stops the upgrade, and so does an earlier upgrade that did not finish.
2. It stages the new release under `/var/lib/dezk/runtime/releases/<commit>`, beside the release that serves.
   It checks a release that an earlier run staged again with `release_bundle.py check-staged`.
3. It makes a folder for this upgrade, `/root/dezk-community-private/upgrade-host-files-<random>`.
   The folder gets a copy of the unit, its start scripts, the expiry timer and its unit, and `dezk-manage` of the release that serves.
   The manifest records whether the unit and the timer are enabled and whether the timer is active.
   The file `manifest` in the folder lists what the folder holds.
4. It installs Firecracker and the diagnostic guest image from the bundle, if they changed.
   Before it replaces a Firecracker file, a link in `/usr/local/bin` or a diagnostic guest image file, it adds a copy of that file to the folder of step 3.
5. It writes the unit `dezk-community.service`, its start scripts, the expiry timer and its unit, and `dezk-manage` again. The units name no release; `/etc/dezk/community.env` names it.
   An existing timer keeps its schedule during the upgrade.
   If the earlier release had no timer, the upgrade enables and starts the new timer after activation.
6. It runs `scripts/dezk_open_upgrade.py upgrade` of the new release with the host lock and the folder of step 3.
7. When the script ends and the upgrade did not switch to the new release (it failed or it rolled back), it puts back the files of the folder, so the previous release gets its own unit, start scripts, `dezk-manage`, Firecracker and diagnostic guest image.
   It removes a file that the previous release did not have, such as the expiry timer of an earlier install, and it disables that timer.
   Then it removes the folder.
   It keeps the folder when the rollback failed, when the upgrade did not finish, or when it cannot put back a file, and it tells where the folder is.

`dezk_open_upgrade.py` does these steps, and it writes one journal row for each step:

1. `preflight`: it reads the release that serves from `community.env`.
   It reads the databases of the world only from the profiles that a start of the world selects: the control-plane and controller profiles, the alert, network observation and browser profiles that exist, and the connector profiles that the connector pins name.
   It checks the path and digest of each profile against its installed pin or selection record.
   The MCP and web search launch pins must agree with their service markers, roles and connection budgets.
   Both providers can use the same database with separate roles and budgets.
   A missing or changed selected profile stops the upgrade.
   Each profile must name a local database on the installed PostgreSQL port.
   The control-plane profile and the control-plane database must have the database and the identity that the install pinned in `pins/control-plane-database.json`.
   It checks that the volume of the journal folder and the volume of the PostgreSQL data have space for the capture and for a rollback copy, with 5 percent of the volume and at least 2 GiB free after them.
   When the two folders share a volume, the check adds the space for the two copies.
   It checks both staged releases with `release_bundle.py check-staged`.
   Each of these checks comes before the stop.
2. `stop`: it stops `dezk-community.service`.
3. `capture`: it writes a `pg_dump` of each database of the world, the run record and the selection markers of the state root, and a copy of `community.env`. The dump files have mode 0600 in a folder with mode 0700.
   It synchronizes the dumps and the capture folder to disk before it allows migrations.
   If the disk reports a write error, it restarts the previous release.
4. `migrate`: it applies the control-plane and service schema migrations of the new release, as the owner of each schema. Before the migrations, it reads the migration review of the release and the company configuration. After the migrations, it compares the configuration. A change that the review does not name stops the upgrade.
   A refusal of the review only read the database, so the rollback does not restore the database for it.
5. `grants`: it grants the runtime role the table rights of the new release. The open edition keeps no audit record, so this step records no operator action.
   First it removes the write rights that the new release no longer gives.
   For example, the runtime role keeps only read access to the tables that no Community code writes.
   A rollback restores the database dump, which keeps the grants of the previous release.
6. `start`: it changes `community.env` to the new release and its desktop guest image, and starts the service. It waits until the world is ready, for a maximum of 20 minutes.
   A root process must write the exact line `Dezk is ready. Run root: <folder>` for this start.
   An older release can write `Dezk is ready.` when this run folder holds its access file.
   After the line, the service must be active with no restart.
7. `release-skills`: after the activation, it runs `scripts/dezk_open.py release-skills` of the new release, which publishes the new and changed platform skill seeds that the seed scan of the release passed. A failure of this step is in the journal, and the upgrade does not roll back for it.

When `release-skills` fails, the new release serves without its new and changed platform skills.
The upgrade then prints a line that starts with `WARNING: the release skills were not published`, with the reason and the command that publishes them again, and it exits with status 3.
Run that command as root after you correct the cause.
`dezk-manage` gives the database settings under the `DEZK_*` names only. Each published Community release reads them, so the release that a rollback starts also finds them.

An open computer boots the squashfs of its desktop guest image, so the world builds no shared root (docs/editions.md decision 2e).
The upgrade does not remove a guest image.
The images of earlier releases stay in `/var/lib/agent-platform/images`, and the earlier release keeps its own copy.

The installer creates an operation folder in `/var/lib/dezk/upgrades/` before it replaces the first host file.
The `pending` file in this folder gives the path of the saved host files.
The journal and the capture go in the same operation folder.
The file `journal.jsonl` holds the rows.
The logs of the migration steps are in the same folder.

### When an upgrade fails

A failure before the stop does not stop the service.
A refused or interrupted staging can leave an unready folder `/var/lib/dezk/runtime/releases/<commit>`.
The next run of the script removes that folder and stages the release again, because the earlier run marked it with `releases/.staging-<commit>`.
The script refuses an unready folder that has no such mark; remove it yourself and run the script again.
The script puts back the host files of the release that serves, and that release continues to serve.
A failure after the stop starts a rollback:

1. The upgrade stops the service.
2. If a migration started, it restores each database from its capture into a new database, `<database>_restore_<time>`, and then gives that database the name of the database.
   The migrated database stays under the name `<database>_failed_<time>` for inspection.
   If a database with one of these two names exists, the rollback stops and does not change or remove that database.
3. It puts back the run record, the selection markers and `community.env`.
4. It puts back the unit, its start scripts, `dezk-manage`, Firecracker, the diagnostic guest image and the timer state of the earlier release, and it reloads systemd.
5. It starts the earlier release and waits until the world is ready.

The command then exits with code 1, and it gives the failed step and the journal folder.
The upgrade waits for a running database command to end before it rolls back after a stop signal.
If the upgrade cannot record the activation, it rolls back.
If the rollback cannot record its result, the operation stays pending for the operator.

Exit code 4 means the new release serves, but a final operation failed after activation.
Check the operation journal, the saved host files, any temporary database target named in the error, and the expiry timer.
If this release introduced the timer, complete its activation with `sudo systemctl enable --now dezk-community-expiry.timer`.
Run the release-skills command for the serving release after the repair.
If the operation is still pending, mark it as resolved only after these checks.

Exit code 2 tells that the rollback also failed.
Then the service possibly does not run. The capture and the journal stay in the journal folder.
Restore the capture with `pg_restore` as the `postgres` account.
The folder of the kept host files stays in `/root/dezk-community-private`; the message of the script gives its name.

After a failed rollback, a power loss or an interrupted host file replacement, check the named operation folder.
The install, upgrade and administrator-link commands refuse a pending operation.
The journal can be absent if the installer stopped before it started the database checks.
Repair the install first.
Then mark that upgrade as resolved, and run the script again:

```sh
sudo touch /var/lib/dezk/upgrades/<operation-folder>/resolved
```

When the rollback is complete, remove the database that it kept:

```sh
sudo -u postgres dropdb -p 55432 <database>_failed_<time>
```

### What the upgrade keeps

The upgrade does not remove an earlier release, a capture or a kept database.
Remove a release folder only when `community.env` does not name it.
Keep the release that served before the last upgrade, because a manual return to it needs its folder.
Remove an old journal folder when you do not need its capture.

A release from before the record expiry has no `expire` command.
A manual return to such a release keeps the timer `dezk-community-expiry.timer`.
Each run of the timer then deletes no record.
After a manual return to such a release, disable the timer as root:

```sh
sudo systemctl disable --now dezk-community-expiry.timer
```

Later upgrades preserve the timer state.
To resume the schedule, run `sudo systemctl enable --now dezk-community-expiry.timer`.

The capture is not a backup.
The open edition has no backup service, and a failure of the host disk also loses the capture.

## Connectors

The open edition has no OAuth (docs/editions.md decision 2b).
It does not start OAuth connectors, a sign-in to MCP servers, or a store for delegated tokens or MCP client secrets.
This is also true when OAuth client settings are in the environment of the service.
The connection pages of OAuth connectors and their sign-in return addresses are not available.
An agent can use an MCP server of the company that needs no sign-in: a server that needs no credential, or a server that takes a plain key that a member pastes.
The open secret store keeps only model provider keys, web search keys, the pasted plain keys of MCP servers and the seeds of the sign-in authenticators.
It refuses the tokens of the built-in OAuth providers and the secrets of a sign-in to an MCP server.

## Skills that come with Hermes

An agent's computer in the open edition also offers the skills that come with Hermes in the computer image.
They are read-only, and a member's own skill of the same name is used instead.
The commercial edition does not offer them.
These skills are not offered, because they do not work in a Dezk computer or conflict with its rules:

- `apple-notes`, `apple-reminders`, `findmy` and `imessage`: they work only on macOS.
- `claude-code`, `codex` and `opencode`: they run a second agent with its own model key, outside the host loop and the host model gate.
- `hermes-agent`: it changes the Hermes configuration, which Dezk sets.
- `computer-use`: it needs a Hermes tool that a Dezk computer does not offer.
- `inspecting-hermes-desktop-dom`: it is for the Hermes desktop application.
- `hermes-agent-skill-authoring`: it writes skills directly; in Dezk the member saves a skill that the agent drafts.
- `teams-meeting-pipeline`: it needs the Hermes Teams gateway and incoming Teams webhooks.
- `product-price-monitor` and `competitor-news-monitor`: they schedule with a Hermes tool; Dezk routines schedule work.

For Google Workspace, use the Hermes `google-workspace` skill.
The member gives the agent a Google OAuth client file, and the agent runs the skill's setup in the computer.
The member makes this client in the Google Cloud console as a "Desktop app" client.
When the member's account is in a Google Workspace organization, set the user type of the OAuth consent screen to **Internal**.
An Internal client must be in a Cloud project of that Workspace or Cloud Identity organization, and a Workspace administrator can have to approve its access.
Google does not review an Internal client, also for the restricted Gmail and Drive scopes, and no Google security assessment (CASA) is necessary.
Only accounts of that organization can use an Internal client.
A member with no Workspace organization keeps the client in "Testing" status and adds the own account as a test user.
Google permits at most 100 test users.
For these scopes, the refresh token that the skill keeps stops after 7 days; the member then runs the skill's sign-in again with the same client.
A published External client with restricted scopes needs Google verification, except in the cases that Google lists, such as personal use.
Google also requires a security assessment when restricted data is stored on a server or passes through one.
Read [Google's restricted scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification) for the exceptions and the conditions.
The Dezk project does not provide a verified Google client for Community installs.
The skill keeps the member's Google token in the computer, in `/run/workspace/hermes/google_token.json`.
The agent, and any program that runs in the computer, can read this token.
The open edition does not protect this token from the agent.
Other skills that use the member's own account, such as `himalaya`, `github`, `notion`, `airtable`, `box` and `xurl`, also keep their credentials in the computer.
The network rules of the company still apply: with a rule other than `allow-all`, the company must allow `accounts.google.com`, `oauth2.googleapis.com` and the Google API hosts that the member uses.
Microsoft 365: Hermes has no delegated Microsoft 365 access, so there is nothing to turn on.

## What the open edition does not protect

- No protection at rest from the host: the open edition encrypts conversation content, attached files and computer disks, but with key files on the same host (docs/editions.md decision 4, amendment of 2026-11-24).
  The conversation keys and disk keys are in `/var/lib/agent-platform/state/community/local-keys`, readable by root and the service user that owns each folder.
  This encryption is an application guard: it protects a copy of the data without that folder, such as a database dump or a disk image, and not a copy of the full state root.
  There is no KMS, no key audit, no key rotation and no key backup.
  A loss of the key folder makes the content and disks unreadable.
  Other database rows and the model keys are in plain form on the host disk.
  Use an encrypted disk or volume for the host.
- No audit: the open edition keeps no audit record of privileged effects. Its audit consumers reach processes that keep no record.
- No backup and no restore. A failure of the host disk loses all data. The capture of an upgrade is on the same disk, and only the rollback of that upgrade uses it.
- No KMS. Root on the host can read every secret.
- The web interface listens only on loopback. The script does not install an edge proxy, a public certificate or a firewall rule.
- Members sign in with a password and an authenticator app (ADR 0245). The authenticator seeds are in the open secret store under the state root, readable by root, with no encryption at rest. There is no sign-in with an identity provider and no SCIM.
- The set-up and invitation links are bearer secrets for 24 hours: whoever opens a link first sets the password. An install without a mail server (`DEZK_EMAIL_HOST`) sends no email, so the administrator gives each link by a private way.
- The per-member computer is a Firecracker microVM. That is the operating-system boundary between a member's computer and the host. Agents that share one computer are not isolated from one another.
- The model endpoint is yours. The edition does not check what it does with the text that it receives.

These controls are host configuration and application guards, except the microVM, which is an operating-system boundary.
