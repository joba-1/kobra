# kobra

Command-line tools for the **Anycubic Kobra S1**: slice, upload, start, watch and
look at your printer from a terminal, over your own network. No slicer GUI in the
loop and no Anycubic cloud account needed once it is set up.

```console
$ kobra status
printer: busy   nozzle 265/265 C   bed 85/85 C
  job:   housing.gcode
  state: printing   layer 41/125   33%   remain 2h07m
$ kobra slots
box 0  temp 25C  humidity 0
  slot 1: PETG   rgb(174, 188, 206)    (use --slot 1)
  slot 2: PETG   rgb(26, 26, 26)       (use --slot 2)
  ...
$ kobra snapshot            # one picture from the chamber camera
```

What you get:

* **Status and control** - state, temperatures, layer and ETA, pause / resume / stop,
  fans, speed mode, homing and moving the head, filament slots of the multi-colour
  box (ACE), filament drying, chamber camera snapshots and stream.
* **Headless slicing** - `kobra-slice` drives AnycubicSlicerNext from the command
  line (it has no per-setting flags, so the tool patches a copy of your profiles) and
  reads the result back out of the gcode to confirm that every setting took.
* **Print start over the LAN** - `kobra-print` uploads a gcode file and starts it,
  including multi-material jobs.
* **Unattended prints** - a watchdog mails you when a print stalls, pauses or fails,
  with a picture of the plate, and a logger that records every fault the printer
  announces (fault reasons are pushed, not queryable, so something has to be listening).
* **Calibration helpers** - find out how much a material shrinks so that holes and
  press fits come out the right size (`kobra-dimcal`, optional, see below), and a
  self-test that records what the printer answers so you can check it again after a
  firmware or slicer update.

> **Unofficial.** This project is not affiliated with or endorsed by Anycubic. The
> printer's protocol is not documented; it was worked out by watching the printer
> and the slicer talk to each other. It was developed on a Kobra S1 with an ACE
> multi-colour box, **printer firmware 2.7.2.7** and **AnycubicSlicerNext 1.3.7.3** on
> Linux. Other firmware versions, other Kobra models or other slicer versions may
> behave differently. A firmware update can break any of it: run
> `kobra-selftest record` before you update and `kobra-selftest check` afterwards.
> You use the tools at your own risk; a print start moves hot parts.

## What you need

The tools are plain Python 3 and shell scripts - no `pip install`. Which extra
programs you need depends on what you want to do:

| You want to | You need |
|---|---|
| anything at all | Linux, Python 3, the printer on your LAN, and the printer **paired once with AnycubicSlicerNext over the LAN** (that is where the credentials come from) |
| `kobra status`, `slots`, `pause`, `move`, `dry`, ... | nothing else |
| `kobra snapshot`, `kobra stream` | `ffmpeg` |
| `kobra mqtt sub\|pub` (talk to the printer with the mosquitto tools) | `mosquitto-clients`, and `socat` unless the bridge service runs |
| `kobra-print` | `curl` |
| `kobra-slice`, `kobra-3mf` | AnycubicSlicerNext installed, started once, with your printer's profiles; optionally a [distrobox](https://distrobox.it) if the slicer lives in a container; `numpy` for `kobra-slice --center` |
| `kobra-dimcal` | OpenSCAD |
| the logger and bridge services | systemd (user services) |
| mails (`kobra-watch.py`, `kobra-mail-shots`) | a small mail script of your own, see *Mail* below |

## Install

```bash
git clone https://github.com/joba-1/kobra.git
cd kobra
mkdir -p ~/bin ~/.config/systemd/user          # ~/bin must be on your PATH
install -m 755 kobra kobra-* ~/bin/
cp dimcal.scad ~/bin/                          # only for kobra-dimcal (optional), it must sit next to it
kobra-setup                                    # once: credentials from the slicer's config
kobra status                                   # does the printer answer?
```

`kobra-setup` reads the slicer's configuration (`~/.config/AnycubicSlicerNext/`),
unpacks the printer's address, login and client certificate and writes them to
`~/.config/kobra/` with mode 600. Nothing secret is stored in this repository. Run it
again if authentication starts failing, for example after a firmware update.

Optional services (user units, no root needed):

```bash
# the logger: keeps listening and records faults in ~/.config/kobra/events.jsonl
cp systemd/kobra-logger.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now kobra-logger

# optional: the printer in Home Assistant (local MQTT broker with HA's MQTT integration)
cp kobra-ha ~/bin/ && chmod +x ~/bin/kobra-ha
cp systemd/kobra-ha.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now kobra-ha

# a steady plain-MQTT bridge on 127.0.0.1:1884, only for the mosquitto tools.
# Edit the printer's address in the unit first (the word kobra.job).
cp systemd/kobra-bridge.service ~/.config/systemd/user/
systemctl --user enable --now kobra-bridge
```

Without the logger, `kobra status` still works - it just asks the printer directly
(about 0.3 s) instead of reading the logger's cache (about 0.04 s).

### As system services (job6)

The three long-running parts - `kobra-logger`, `kobra-ha` and `kobra-bridge` - can
run as system services under their own user instead of user services from `~/bin`:

```bash
sudo ./install.sh            # install / update; --uninstall removes the units
```

| What | Where |
|---|---|
| programs the services run | `/usr/local/lib/kobra/bin` |
| credentials, `env`, `mail.env` | `/etc/kobra` (root:kobra 0640, copied once from `~/.config/kobra`) |
| status cache `last_seen.json` (rewritten every 2 s) | `/run/kobra` - in memory, recreated at boot (`/etc/tmpfiles.d/kobra.conf`) |
| `events.jsonl`, `mail-shots.log`, `watch-*.log` | `/var/log/kobra` |
| home of the user `kobra`, mailed snapshots | `/var/lib/kobra` |

The installing user joins group `kobra` and gets ACLs on these places. The
command-line tools look there whenever the directories exist (`KOBRA_CONF_DIR`,
`KOBRA_RUN_DIR`, `KOBRA_LOG_DIR` override), otherwise everything stays in
`~/.config/kobra` as before. Per-user state (profiles, baselines, `last_mesh`)
stays in `~/.config/kobra` either way. After re-running `kobra-setup`, copy the new
credentials to `/etc/kobra` (delete them there and run `install.sh` again).

## First steps

```bash
kobra status                  # state, temperatures, layer, ETA
kobra slots                   # what the multi-colour box holds, slots 1-4 left to right
kobra snapshot plate.jpg      # is the plate clear?
kobra help                    # every subcommand, one line each
```

Slice and print a model:

```bash
kobra-profiles list           # which profiles does the slicer know?
kobra-slice model.stl -o /tmp/job.gcode --filament "PETG" --layer 0.2
#   prints ETA and filament use, read back from the gcode - check the profile
#   line it echoes before you print
kobra snapshot                # plate clear?
kobra-print /tmp/job.gcode --slot 2
kobra status                  # and again, while it runs
```

* Filament slots are numbered **1-4, left to right**, everywhere a human sees one.
* `--filament` and `--process` take part of a profile name and prefer your own
  profiles over the shipped ones. Always include the printer in the substring
  (`"PLA @Anycubic Kobra S1"`), or you can match another printer's profile.
* A multi-colour job names every slot it uses: `kobra-print job.gcode --slot 1,2,3,4`.
  Build the project with `kobra-3mf out.3mf a.stl:1 b.stl:2` and slice it with
  `kobra-slice out.3mf`.
* Walk away from a print safely: `kobra-watch.py --label name --job job.gcode --gcode /tmp/job.gcode`.

Every tool answers `--help`. `kobra help <command>` explains one subcommand in full.

## The tools

| File | Purpose |
|---|---|
| `kobra` | status, watch, slots, camera, snapshot, stream, speed, pause/resume/stop, move/home/service, fan, dry, setslot, log, why, raw |
| `kobra-setup` | extract the printer credentials from the slicer's config (once per machine) |
| `kobra-slice` | STL or 3mf to gcode via AnycubicSlicerNext, with read-back of what was applied |
| `kobra-3mf` | build a multi-material 3mf from several STLs, one filament slot each |
| `kobra-print` | upload and start; slot mapping, bed-mesh decision, timelapse |
| `kobra-profiles` | compare and move settings between the slicer GUI and the command line |
| `kobra-watch.py` | watch one print from start to finish, mail on fault, pause or stall |
| `kobra-mail-shots` | mail a few chamber snapshots, ad hoc or for another script |
| `kobra-logger` | systemd user service: log every state change and fault |
| `kobra-ha` | systemd user service: the printer in Home Assistant over MQTT discovery - status sensors, buttons for pause, resume, cancel (each only available when it makes sense), photo and photo by mail (3 photos about 1 s apart while a job runs, else one), a camera "Foto" (button "Sensorfoto") with the time it was taken ("Foto aufgenommen") |
| `kobra-dimcal`, `dimcal.scad` | optional: print test rings in a material, measure them, get the size correction for that material (see below) |
| `kobra-selftest` | record what the printer answers, check it again after an update (read-only) |
| `systemd/` | user units for `kobra-logger` and `kobra-bridge` |

## Optional: parts that come out the right size (`kobra-dimcal`)

Printed holes come out smaller than modelled, and by how much depends on the filament.
For anything that has to fit - a press fit, a lid, a bearing seat - you need to know the
correction for that material. `kobra-dimcal` finds it with one test plate (about 35
minutes and 11 g of filament). You do not need it to print anything else.

```bash
kobra-dimcal print --filament "PETG" --slot 2   # renders, slices and starts the plate
# measure every ring with calipers (bore and outer diameter), write a CSV:
#   set,nominal_bore,bore,outer
#   front-left,10,9.62,13.75
kobra-dimcal analyse measurements.csv           # prints the correction for this material
```

The plate carries concentric rings with 10, 20, 40 and 70 mm bores, in two identical sets
on opposite corners of the plate. The 10 mm ring is what separates the two kinds of error:
a constant offset in millimetres (the same at every size) from a proportional one (a
percentage of the size). The analysis tells you which one you have, and therefore how much
to enlarge a bore in your CAD model, for example "+1 %" or "+0.4 mm". It needs OpenSCAD
(it renders `dimcal.scad`, which is in this repository), and the slicer like `kobra-slice`.
`kobra-dimcal --help` and the header of the script explain the method in full.

## Configuration

Everything works without configuration once `kobra-setup` has run. These environment
variables adjust the defaults, which are those of the author's own setup:

| Variable | Used by | Meaning |
|---|---|---|
| `KOBRA_MACHINE` | `kobra-slice` | name of your machine profile (default: a profile named "... joba hardened z+0.15") |
| `KOBRA_Z_OFFSET` | `kobra-slice`, `kobra-3mf` | default `--z-offset`, 0.15 |
| `KOBRA_START_SPEED` | `kobra-slice` | default `--start-speed` for the first layer, 20 mm/s (0 = profile speed) |
| `KOBRA_COLOR_SPEED` | `kobra-slice` | default `--color-speed`, 10 mm/s for every filament but the first-layer one (0 = off) |
| `KOBRA_FILAMENT` | `kobra-slice` | default `--filament` substring |
| `KOBRA_PROCESS` | `kobra-slice` | default `--process` substring |
| `KOBRA_PROFILE_DIR` | `kobra-slice` | where to read user profiles instead of the slicer's own folder |
| `KOBRA_SLICER_BOX` | `kobra-slice` | distrobox to run the slicer in; empty means run it directly. Default: directly if `AnycubicSlicerNext` is on `PATH`, else a box called `ubuntu-nvidia` |
| `KOBRA_3MF_TEMPLATE` | `kobra-3mf` | a 3mf saved from the slicer for your printer, whose filament and print settings are reused (or pass `--vorlage`) |
| `KOBRA_OPENSCAD_HOST` | `kobra-dimcal` | render on this host over ssh when OpenSCAD crashes locally |
| `KOBRA_MAILER` | `kobra-watch.py`, `kobra-mail-shots` | the mail script, default `~/bin/send-mail.py` |
| `KOBRA_HA_BROKER`, `KOBRA_HA_PORT` | `kobra-ha` | MQTT broker Home Assistant listens to, default `localhost` `1883` |
| `KOBRA_HA_USER`, `KOBRA_HA_PASSWORD` | `kobra-ha` | broker login, default none |
| `KOBRA_HA_POLL_S` | `kobra-ha` | seconds between status updates, default 10 |
| `KOBRA_HA_DISCOVERY` | `kobra-ha` | HA discovery prefix, default `homeassistant` |
| `KOBRA_SNAPSHOT_DIR` | `kobra-mail-shots` | where the snapshots are kept before they are mailed |

State lives in `~/.config/kobra/`: `conn.json` and the certificates (secret, mode 600),
`last_seen.json` (the logger's cache), `events.jsonl` (the fault log), `baseline/`
(what `kobra-selftest` recorded).

### Mail

`kobra-watch.py` and `kobra-mail-shots` do not send mail themselves. They call a
script of yours, `~/bin/send-mail.py` or `$KOBRA_MAILER`, as
`send-mail.py SUBJECT [--attach FILE]...` with the message body on standard input, and
expect exit status 0 on success. Any wrapper around `sendmail`, `msmtp` or an SMTP
library will do. Without it the tools still run; they only log that a mail failed.

## Safety

* **Starting a print moves and heats the machine.** Look at the plate first
  (`kobra snapshot`), and read the profile and slot lines the tools echo.
* `kobra stop` asks for `--yes`. `kobra raw <type>` publishes to a real topic of the
  printer; an invented type is not a harmless no-op, so only use names the tools
  already know.
* Never push the print head by hand; use `kobra release` first.
* **No filament changes between materials whose nozzle temperature ranges do not
  overlap** (PETG and PLA, for example). `kobra-slice` and `kobra-print` refuse such a
  job; `--allow-temp-mismatch` overrides it (on both). The old filament is still in the
  nozzle during the change, and a change from hot to cold or cold to hot has clogged it.
* The printer answers only when asked, and the reason for a fault is pushed, never
  queryable. If you want to know why a print stopped, run `kobra last-error` first - it
  reads what the logger heard; `kobra why` only catches a reason that is broadcast
  while it listens.

## How it is put together

`kobra` is the wire to the printer and nothing else: MQTT over mutual TLS (port 9883),
one subcommand per request, no dependency beyond the Python standard library.
Everything that needs something else is a program of its own, next to it:

* **A different dependency means a different program.** The slicer, OpenSCAD and the
  mail script each get their own tool, so `kobra status` works on a machine that has
  none of them.
* **A different lifetime means a different program.** `kobra` answers and exits;
  `kobra-logger` runs for ever, `kobra-watch.py` for the length of a print.
* **Everything else belongs inside `kobra`.** If it only needs the MQTT connection, it
  goes in and shares the status cache and the slot numbering.
* **Tools call each other by name, not by copy.**

Two ideas run through the code:

**Verify against the gcode, never against the request.** The slicer is driven by
patching undocumented profile files, and a renamed or ignored key would otherwise
print the requested value next to a claim that it was applied. `kobra-slice` reads
temperature, bed temperature, placement, walls and layer heights back out of the
finished gcode and says so when a request did not take.

**Trust the printer's reply, not the fact that it replied.** Many requests are answered
with code 200 and ignored. The commands check for the state they asked for and exit
non-zero when the printer does not report it.

## Further reading

* [AGENTS.md](AGENTS.md) - for anyone changing the tools: where new code goes, how to
  find out what the printer understands by tracing the slicer, protocol quirks found
  so far (upload fields, firmware typos, status codes).
* `kobra help`, `<tool> --help` - the command reference, generated from the code.
* `kobra-selftest checklist` - what to try by hand after a firmware or slicer update.

## License

Copyright (C) 2026 Joachim Banzhaf. Released under the
[GNU General Public License, version 3](LICENSE).
