# kobra

Command-line control for an **Anycubic Kobra S1** over the LAN — no slicer GUI,
no Anycubic cloud account. Headless slicing, upload and start, live status,
chamber camera, and an unattended-print watchdog that mails when something
goes wrong.

Everything talks to the printer's own MQTT broker over mTLS, using credentials
extracted from the slicer's config by `kobra-setup`. No credentials live in
this repository.

## Tools

| File | Purpose |
|---|---|
| `kobra` | status, watch, slots, camera, snapshot, stream, speed, pause/resume/stop, move/home/service, log, why, raw |
| `kobra-slice` | STL or 3mf → gcode via AnycubicSlicerNext, driven by profile patching |
| `kobra-3mf` | build a multi-material 3mf from several STLs, one filament slot each |
| `kobra-print` | upload + start, slot mapping, bed-mesh decision, timelapse |
| `kobra-profiles` | compare and move settings between the slicer GUI and the CLI |
| `kobra-setup` | extract the mTLS credentials from the slicer config (run once) |
| `kobra-logger` | systemd user service: subscribe 24/7, log every state change and fault |
| `kobra-watch.py` | watch one print start to finish, mail on fault/pause/stall |
| `kobra-mail-shots` | mail a few chamber snapshots, ad hoc or on behalf of another script |
| `kobra-dimcal` | dimensional calibration for a material: print rings, measure, get the rule |
| `kobra-selftest` | record what the printer answers today, check it again after a firmware or slicer update (read-only) |
| `dimcal.scad` | the ring model `kobra-dimcal` renders |
| `systemd/` | user units for `kobra-bridge` and `kobra-logger` |

Every one of them answers `--help`. `kobra help` lists its own subcommands and
the other tools.

## Architecture

`kobra` is the wire to the printer and nothing else: MQTT over mTLS, one
subcommand per request, no other dependency. Everything that needs something
else — the slicer, OpenSCAD, a mail transport, a long wait — is a separate
program next to it, not a subcommand.

That is the whole rule, and it is why the tools are split the way they are:

* **A different dependency means a different program.** `kobra-slice` and
  `kobra-3mf` need AnycubicSlicerNext installed, `kobra-dimcal` needs OpenSCAD,
  `kobra-mail-shots` needs a working `send-mail.py`. Folding any of them into
  `kobra` would mean `kobra status` fails on a machine that only wants to look
  at the printer.
* **A different lifetime means a different program.** `kobra` answers and
  exits. `kobra-logger` runs forever as a service, `kobra-watch.py` runs for
  the length of a print, `kobra-mail-shots` for the length of a snapshot
  series. Mixing the two lifetimes in one entry point is how a status query
  ends up blocking for an hour.
* **Everything else belongs inside `kobra`.** `kobra speed --window` slows a
  range of layers down; it used to be `kobra-speed-window.sh`, which had to
  pick its own status output apart with `sed` to learn the layer number.
  Anything that only needs the MQTT connection goes in, and the shared
  helpers — the status cache, the speed-mode names — are then there for it.
* **Scripts call each other by name, not by copy.** `kobra-watch.py` shells out
  to `kobra-mail-shots` instead of taking its own snapshots, and
  `kobra-print` shells out to `kobra speed` instead of opening a second MQTT
  connection. A second implementation of the same query is a second thing to
  keep correct.

The one deliberate exception is the connection code in `kobra-logger`, which is
duplicated from `kobra` rather than imported: these are standalone scripts in
`~/bin`, not a package, and a shared module would make every one of them
depend on an install step.

Working on the tools themselves (where new code goes, deploying, finding new printer commands by tracing the GUI,
protocol quirks): see [AGENTS.md](AGENTS.md).

## Install

```bash
cp kobra kobra-* ~/bin/ && chmod +x ~/bin/kobra*
cp systemd/*.service ~/.config/systemd/user/
kobra-setup
systemctl --user enable --now kobra-logger
```

## Typical run

```bash
kobra slots                                    # what is loaded?
kobra-slice model.stl -o /tmp/job.gcode --filament "PETG" --layer 0.2
kobra snapshot                                 # plate clear?
kobra-print /tmp/job.gcode --slot 2
kobra status                                   # state, temps, layer, ETA
```

## Design notes

Two ideas run through the whole codebase and are worth keeping:

**Verify against the gcode, never against the request.** The slicer is driven
by patching undocumented profile JSON, so a renamed or ignored key would
otherwise print the requested value next to a claim that it was applied, and
the resulting bad print gets blamed on the filament. `kobra-slice` reads
temperature, bed temperature, placement, wall count and layer heights back out
of the finished gcode and says explicitly when a request did not take.

This is not paranoia. Three keys were caught being silently dropped while
building `kobra-3mf`: `z_offset` written as a JSON number instead of a string
(the slicer skips the whole entry), `layer_height` left at the inherited 0.25
because a user profile is a sparse overlay whose `inherits` chain nobody had
resolved, and the purge line still drawn at the old height after a z-offset
change. Each one produced a file that looked right in every summary.

It also catches errors in the reading, which is the harder case. On 2026-09-06
`initial_layer_speed = 30` was reported here as ignored, the slicer supposedly
emitting 45 mm/s regardless — and a whole tool was written to work around it.
The measurement was wrong: it had counted `G1 E-1.2 F2700`, a retraction, as a
print move. Filtering for moves with X/Y **and** a positive E showed the slicer
obeying the setting exactly. The workaround was deleted;
`kobra-slice --start-speed` remains because capping the first layers is still
sometimes wanted, not because the slicer needs correcting.

**The printer only answers when asked.** It never pushes `info/report`
spontaneously, and fault reasons are broadcast rather than queryable. That is
what `kobra-logger` exists for: a fault nobody was listening for is otherwise
lost, so it stays subscribed and appends to `~/.config/kobra/events.jsonl`.

Operating knowledge that is about *this machine* rather than the code — bed
shape, calibrated z-offset, filament profiles, failure codes — lives on the
`SkillKobra` wiki page, not here.

## Provenance

This repository has two roots, and the merge that joined them is dated
2026-09-09.

The older line is `/data/joachim/git/kobra` on **job7**: local, without a
remote. On 2026-09-06 job7 was powered off, so the tooling was reconstructed on
**job6** from the deployed copies in `~/bin` and pushed here. That copy warned
that the two would drift apart for good unless the histories were grafted
together — and they did. For three days both were edited, neither knew about
the other, and the per-layer stall budget and the speed-mode warning existed
only in `~/bin` on job6 while `kobra-3mf`, `kobra-profiles` and the whole
multi-material path existed only on job7.

Both histories are now in here, joined with `--allow-unrelated-histories`. The
tree is job7's, because for every file both sides had, job7's was the newer;
`dimcal.scad` and `README.md` came from job6. **There is one repository from
here on**, this one, with `origin` on GitHub. A working copy without a remote
is how this happened, so any second copy gets `origin` set before it gets
edited.
