# Dockhand

TrueNAS helper scripts: give it a GitHub link or an image name, answer a few questions, and it
installs the app as a normal TrueNAS **Custom App**, which can be changed later
with **Edit** in the TrueNAS web page.

Status: before 1.0. Used on TrueNAS SCALE 25.10, whose field names it was
checked against; on other versions it warns and may fail with unknown-field
errors. Built for a trusted home network: it runs as root in the TrueNAS
shell, so only run it on links you trust. For access from outside, use a VPN
or an https reverse proxy with its own sign-in, not an open port.

## Using it
Needs TrueNAS SCALE 24.10 or later (apps on Docker), run as root in
**System → Shell**.

1. In the TrueNAS shell, download the newest release:
   ```sh
   curl -fsSLo dockhand.pyz https://github.com/ZachCurry13/dockhand/releases/latest/download/dockhand.pyz
   ```
   Or build `dist/dockhand.pyz` yourself with `make build` (see Developing)
   and copy it to the NAS.
2. Optional, once: make `dockhand` a command (TrueNAS's root shell is zsh):
   ```sh
   echo "alias dockhand='python3 /root/dockhand.pyz'" >> ~/.zshrc && source ~/.zshrc
   ```
   Check after a TrueNAS update that `dockhand --version` still works; if
   not, repeat this step.
3. Run it, with or without the link:
   ```sh
   dockhand https://github.com/<owner>/<repo>
   dockhand ghcr.io/<owner>/<app>
   ```
   (or `python3 dockhand.pyz ...` without step 2). Without a link it asks
   for one first. Questions show as dialog boxes when `whiptail` is on the
   system (TrueNAS 25.10 has it), and as typed prompts otherwise or when the
   screen is very narrow. It also works over SSH (`ssh -t root@<nas>`) from
   another computer or a phone terminal app.
4. The first time, it asks a few setup questions and saves the answers in
   `~/.config/dockhand/settings.json` on the NAS:
   - where apps keep their files by default: **datasets** that Dockhand makes
     (`<parent>/<app>/<folder>`, owned by the app's user) or **ixVolumes**
     (TrueNAS makes and manages them);
   - the parent dataset for app datasets, such as `<pool>/appdata`;
   - the user and group ID apps run as (default `568`, TrueNAS's `apps` user);
   - optional shared folders, each an existing `/mnt/...` folder: Data (one
     folder holding your media), Downloads, Movies, TV, Music, Books, Comics,
     Audiobooks, Podcasts, Photos and Backups, plus a fast-pool dataset for
     caches and databases. For each one Dockhand lists matching folders it
     finds up to three levels under `/mnt` (`/mnt/<pool>/media/movies`), and
     offers a folder browser or a typed path for anything else. Only folder
     names are read; TrueNAS's own hidden folders are skipped.

   `dockhand setup` (or `--setup`) changes them later. A damaged settings
   file stops Dockhand with its name; it is never overwritten.

   At install, an app folder named like a shared folder (`/movies`, `/tv`,
   `/downloads`, also under `/data/` or `/media/`) uses yours, and `/cache`,
   `/transcode` and database folders go to the fast pool. `/data` and
   `/media` are always asked, even with Default settings: for many apps
   they hold the app's own files, not your media. Dockhand never changes
   an existing shared folder. Setup and install test, as the app's user
   (ACLs included), whether it can read and write each one. When it can't,
   Dockhand offers to add that user to the folder's permissions (POSIX ACLs;
   every existing entry is kept, files already inside keep theirs). Setup can also create a missing shared folder, owned by that user.
5. Pick **Default settings** to accept every value Dockhand can work out
   itself; it then asks only what it can't (such as a password the compose
   file requires) and what needs a yes (such as settings it won't apply).
   **Advanced settings** asks everything, each with a default Enter takes.
   The storage style can be switched for one app, and any single
   folder can be pointed at an existing `/mnt/...` path (a media library, say).
6. Check the summary and pick **Install it**, or **Change answers** to go
   through every question again before anything is installed.

Add `--dry-run` to see what would be installed without installing anything,
and `--compose <file>` to use a compose file that isn't on GitHub.

## Commands
```sh
dockhand <GitHub link or image>   # install an app
dockhand list                     # installed apps: port, companions, state if not running; pick one to edit
dockhand edit <number or name>    # change a Custom App: version, ports, environment, limits, GPU
dockhand check                    # newer versions for every app, release notes, update with undo
dockhand restart <number or name> # stop and start an app and its companions (also: start, stop)
dockhand logs <number or name>    # why an app doesn't run: its last log lines and TrueNAS's errors
dockhand remove <number or name>  # remove a Custom App and its companions; folders stay
dockhand setup                    # change saved settings, shared folders and default limits
dockhand update                   # update Dockhand now
dockhand version                  # show the version
dockhand help                     # also -h or --help
```
`edit` only changes Custom Apps; catalog apps (Plex, Immich, …) keep their own
Edit page in TrueNAS. Folders are changed there too. `edit` reads the app's
current settings, changes what was picked and sends the whole set back, then
TrueNAS restarts the app.

**Checking for updates.** `dockhand check` lists every app with a newer
version: Custom Apps pinned to a version (from the image registry), Custom
Apps on `latest` (TrueNAS's own note that a newer image is out) and catalog
apps (updated in TrueNAS). For images from GitHub it shows the release notes. Versions come from the
registry (up to 5,000 tags); an image with more is cut off, so Dockhand also
asks GitHub for the project's newest release and says when it could only read
part of the list. An app that is stopped can't be checked for a newer `latest`
image: TrueNAS only looks at running apps.
It then offers to update each Custom App, No by default. Before updating it
takes a ZFS snapshot of the app's own datasets (never shared folders such as
Movies); if the app doesn't run afterwards, it offers the old settings and
the data from the snapshot back. Snapshots stay until deleted in TrueNAS,
or until nightly updates clean them up (below). A `latest` app can't get its
old image back, only its data. Changing the
version in `dockhand edit` takes the same snapshot.

**Nightly updates (off unless turned on).** `dockhand setup` asks whether to
update apps on `latest` every night. Yes adds a cron job in TrueNAS (System →
Advanced Settings → Cron Jobs, at 3 AM; change the time there), No removes it.
Each night it updates Custom Apps on a tag without a version number (`latest`,
`stable`) when TrueNAS reports a newer image, with a snapshot first, and checks
each app runs afterwards (and still runs 15 seconds later, which catches a crash
loop). Pinned versions and catalog apps are never changed overnight. An app that
doesn't run afterwards is left as it is, with its snapshot. If the new image
couldn't be downloaded (the registry was down), the app keeps running its old
version and `dockhand list` says so. One app's trouble never stops the others.
`dockhand list` and `dockhand check` show last night's result, and
TrueNAS emails the error if email is set up. It then keeps the newest 7
Dockhand snapshots (`dockhand-<date>-<time>`) of each app and deletes older
ones; other snapshots are never touched.

**Removing apps.** `dockhand remove` asks first (No by default), removes the
app with its companions and their shared network, and keeps the data folders;
delete those in TrueNAS's Datasets page if they're no longer needed.

**Download progress.** Before TrueNAS installs or updates an app, Dockhand
downloads the image through Docker and shows a progress bar with megabytes.
TrueNAS then finds the image already there and shows its own status line.
Images that need a login are left to TrueNAS, without the bar.

**Apps that need other containers.** When the app depends on others
(`depends_on`, such as a database or a cache), each becomes its own Custom
App named `<app>-<service>`, installed first and checked to be running; what a
container needs is installed before it. Containers that merely depend on the
app (a proxy in front of it) are not installed.
They all join a Docker network Dockhand makes, `dockhand-<app>`, and keep
their compose names on it, so the app's settings (`DB_HOST=db`) work as
written. Companions publish no ports, so a database isn't reachable from the
network outside the NAS. A required password left empty is generated once
and used by every container that needs it. Auto-updaters such as Watchtower
are left out. The shared network is made with Docker, outside TrueNAS's
own tools; `dockhand list` and `dockhand check` make it again if it is gone.

**CPU, RAM and GPU.** TrueNAS starts apps with no limit, so one app can use all
the CPU and RAM the NAS has. `dockhand setup` can set a default cap for new
apps, and Advanced settings ask per app. An app that goes over its RAM cap is
stopped and restarted, so leave room. When a compose file asks for the graphics
chip (`/dev/dri`), Dockhand offers TrueNAS's Intel/AMD GPU switch instead.
RAM folders (`tmpfs:`) are carried over with their size.

Options: `--dry-run` (show what would be installed, changed, removed, started or stopped), `--compose <file>`
(a compose file that isn't on GitHub), `--no-update` (skip the update check
this once).

**Updates.** On the NAS, each run checks GitHub for a newer release. A newer
`dockhand.pyz` is checked against the release's `SHA256SUMS` and test-started
before it replaces the old one, which is kept as `dockhand.pyz.old`; if any
step fails, Dockhand says so and carries on with the version it has. Turn this
off in `dockhand setup`. To go back one version:
```sh
mv /root/dockhand.pyz.old /root/dockhand.pyz
```
Copies older than 0.4.0 can't update themselves: run the `curl` line from
step 1 once.

## What it does
- Finds the project's compose file (main file first; test and dev files last,
  with a warning when only those exist). In very large repositories it looks
  in the top folder and the usual setup folders (`docker`, `deploy`...).
- With an image name, or a repository without a compose file, reads the
  ports, folders and user handling the image itself declares (from the
  registry; the image is not downloaded). Settings an image doesn't declare
  can be added in **Edit**.
- When a service is only built from source (or names an image that exists
  only where it was built), uses the image the project
  publishes under its own name (`ghcr.io/<owner>/<repo>` or Docker Hub), if
  one exists. Services under `profiles:` (optional extras) are left out.
- Pins the newest release as the version tag when the registry has it, instead
  of `latest`; pinned apps change only when `dockhand check` updates them.
  `dockhand setup` can switch new apps to follow `latest` instead, which
  nightly updates keep current.
- Asks for a folder per mount (default `/mnt/<parent>/<app>/<name>`, or an
  ixVolume), a NAS port per container port, and any value the compose file
  leaves empty. NAS ports are handed out from 31000 up (set in `dockhand
  setup`), skipping ports other apps or the NAS use, so common ports such as
  8080 stay free; the container keeps its own port. Passwords are typed hidden.
- Runs the app as `568:568` (TrueNAS's `apps` user). Images that switch user
  themselves (`PUID`/`PGID`, such as LinuxServer images) get 568 through those
  instead, with TrueNAS's user setting left off.
- With datasets: creates the app's dataset and one child dataset per folder
  (plain folders when the parent isn't a dataset) and gives only the new ones
  to that user. Existing folders are never changed; a warning says
  when the app's user can't read or write one.
- Installs it with TrueNAS's own `midclt` as a Custom App (`ix-app`).

## What it won't do
- Overwrite an app that already exists, or change catalog apps.
- Turn on privileged mode, extra capabilities, devices (other than the GPU), host networking, a
  network mode that goes through another container (a VPN container, say), a
  Docker socket mount, a mount of the NAS's own files (`/proc`, `/etc/...`; the
  time zone comes in as `TZ`) or port ranges, or keep a port bound to one
  address (such as `127.0.0.1`). It names each one it skipped; add them in
  **Edit** if the app really needs them.
- Install a service built from source (`build:`) when the project publishes
  no image under its own name. An image pinned by digest keeps its tag only.
- Read `env_file:` files other than `.env`. For `.env`, the values Dockhand
  asked for are passed on; other files' values have to be added as
  environment variables.
- Save passwords anywhere except the app's own settings in TrueNAS.

Every download has a 15 s timeout and a 2 MB limit; after one timeout the rest
are skipped. Links, names, paths and environment variable names are checked
before they reach TrueNAS, and nothing goes through a shell.

## What Dockhand changes on your NAS, and how to undo it
| Dockhand made | Where to see or remove it |
|---|---|
| Custom Apps | `dockhand remove <app>`, or TrueNAS's Apps page |
| Datasets for app folders (only after asking) | Datasets page; `remove` keeps them on purpose |
| Access entries for the apps user on existing folders (only after asking) | the folder's permissions (Datasets → Permissions) |
| Snapshots named `dockhand-<date>-<time>` | Datasets → Snapshots; nightly keeps the newest 7 per app |
| Docker networks `dockhand-<app>`, shared by an app and its companions | removed by `dockhand remove`; else `docker network rm dockhand-<app>` |
| The nightly cron job "Dockhand nightly app updates" (only when turned on) | `dockhand setup` → No, or System → Advanced Settings → Cron Jobs |
| `~/.config/dockhand/` (settings, last night's result) | delete the folder |
| `dockhand.pyz` and `dockhand.pyz.old` where it was saved | delete the files |

Removing Dockhand itself changes nothing in the apps: they stay normal Custom
Apps, edited in TrueNAS.

## When something doesn't work
- **An app doesn't start:** `dockhand logs <app>` shows its last log lines and
  TrueNAS's last errors for it. Older errors there may already be fixed.
- **A start or stop seems stuck:** a start can take minutes (the image may be
  downloading), and while TrueNAS is quiet Dockhand shows how long it has
  waited. Ctrl-C only stops the waiting; TrueNAS keeps working. `dockhand restart <app>` shows the job that is still running and asks
  whether to cancel it. A large download can look stuck, so give it a while.
- **"503", "EOF" or "timed out" while pulling:** the image registry was
  unreachable for a moment; run the same command again later. An install that
  stopped half-way picks up where it stopped.
- **"manifest unknown", or "pull access denied for <name>":** the image or tag
  doesn't exist (yet). A compose file may name an image that only exists on
  the computer that built it; Dockhand then looks for the image the project
  publishes (`ghcr.io/<owner>/<repo>`, with the same version tag) and stops with
  the reason if there is none: push the version tag so the project's workflow
  publishes it, and make the package public.
- **"denied" or "unauthorized":** the image is private; add a login for that
  registry in TrueNAS's Apps settings, or make the image public.
- **An app runs but a folder is empty or read-only:** the apps user may not
  have access; `dockhand setup` checks the shared folders and offers to fix it.
- **Last night's update left an app stopped:** `dockhand list` says so; its
  snapshot from that night holds the data from before the update.
- **"written by a newer Dockhand":** run `dockhand update`.

## Developing
```sh
python3 -m venv .venv && .venv/bin/pip install pyyaml
make test     # unit tests, no network
make build    # tests, then dist/dockhand.pyz and dist/SHA256SUMS
```
Source is in `src/dockhand/`: `source.py` finds where the app comes from (a
compose file, a repository or an image), `compose.py` reads the compose file
(`variables.py` its `${VARIABLES}`, `yamlload.py` its numbers),
`net.py` talks to GitHub, `registry.py` to image registries, `truenas.py`
builds the Custom App settings and calls `midclt`, `questions.py` holds the
setup and per-app questions (`ask.py` the dialog boxes and prompts),
`settings.py` keeps the saved preferences, and `__main__.py` runs the steps.
The commands on installed apps are in `commands.py`: `apps.py` (list, edit),
`updates.py` and `versions.py` (updating with an undo), `control.py` (start,
stop, restart), `manage.py` (remove, logs), `nightly.py` (the nightly job) and
`companions.py` (apps with a database beside them).
The version is in `__init__.py`; bump it with each release tag (`v` plus that
version), and attach both `dist/dockhand.pyz` and `dist/SHA256SUMS` to the
release, or installed copies won't update to it.
