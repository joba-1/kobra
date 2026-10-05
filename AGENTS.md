# AGENTS.md - working on the kobra tools

For anyone (human or AI agent) changing this repository: the tools that slice, print and watch on the Anycubic
Kobra S1. `README.md` explains what each tool does and how to install it; this file holds the working knowledge that
is easy to lose: where new code goes, how to find out what the printer understands, and the protocol quirks found
along the way.

Operating the printer (settings, calibration, fault handling for one particular machine) is a different job and is
not described here.

## Where new code goes

There is **one** program that talks to the printer, and a handful of programs next to it. `kobra` is the wire:
MQTT over mTLS, one subcommand per request, no dependency beyond the Python standard library. Everything that needs
something else - the slicer, OpenSCAD, a mail transport, a long wait - is its own executable, not a subcommand.

Keep it that way, and put a new thing where the rule says:

 * **A different dependency means a different program.** `kobra-slice` and `kobra-3mf` need AnycubicSlicerNext,
   `kobra-dimcal` needs OpenSCAD, `kobra-mail-shots` needs a mail script. Folding any of them into `kobra` would
   mean `kobra status` fails on a machine that only wants to look at the printer.
 * **A different lifetime means a different program.** `kobra` answers and exits. `kobra-logger` runs forever as a
   service, `kobra-watch.py` for the length of a print, `kobra-mail-shots` for the length of a snapshot series.
   Mixing lifetimes in one entry point is how a status query ends up blocking for an hour.
 * **Everything else belongs inside `kobra`.** If it only needs the MQTT connection, it goes in and gets the shared
   helpers - the status cache, the speed-mode names, the slot numbering. `kobra speed --window` is the worked
   example: as a separate script it had to re-parse `kobra status` with `sed`.
 * **Scripts call each other by name, not by copy.** `kobra-watch.py` shells out to `kobra-mail-shots` for its
   layer-2 series and its periodic sign of life; `kobra-print` shells out to `kobra speed` rather than opening a
   second MQTT connection. A second implementation of the same query is a second thing to keep correct. The one
   place `kobra-watch.py` takes the frame itself - `kobra snapshot`, for an alert and for the finished plate - is not
   a copy but a different job: that picture has to arrive in the *same* mail as the text it belongs to, and a
   detached series cannot do that. The other deliberate exception is the connection code in `kobra-logger`,
   duplicated from `kobra` because these are standalone scripts, not a package.

Configuration is by environment variable with a default that works on the author's machine (`KOBRA_MACHINE`,
`KOBRA_FILAMENT`, `KOBRA_SLICER_BOX`, `KOBRA_MAILER`, ... - the table is in `README.md`). A new setting that depends
on someone's own environment gets a variable of the same kind, not a hard-coded host, path or profile name.

## The repository

`git@github.com:joba-1/kobra`. Tools are run from `~/bin` (copy, then `chmod +x`; user units go to
`~/.config/systemd/user/`, then restart the affected service). `dimcal.scad` must be deployed next to
`kobra-dimcal`; it is loaded from the script's own directory.

The repo is the source of truth; `~/bin` is a deployment, not the other way round - diff the running copy into the
repo before editing if there is any chance it has drifted. Two working copies without a common `origin` drift apart
for good, so give any new copy its remote before editing it, and prefer `git fetch` over copying files between hosts.

The maintainer may keep a further deployment copy of the tools elsewhere (for example inside an AI-agent skill). A
change to a tool reaches such a copy only when that copy is updated too; diff before editing either.

Code review runs when the maintainer asks for it, not as a standing rule. It earns its keep on changes involving
concurrency, reconnect logic or anything else where the failure only shows up under timing (the first
`kobra-logger` cut had a log-rotation race and a reconnect bug that manual testing had missed), and is not worth
it on a fifteen-line edit. Do not add process obligations to this file on your own initiative.

## Finding new printer commands by tracing the GUI

The slicer GUI and the touchscreen know commands `kobra` does not. The GUI is the reference client: do the action
there, read what it sends.

1. **Watch the whole topic tree, read-only.** `kobra mqtt sub -t 'anycubic/anycubicCloud/v1/#' -v` (credentials from
   `kobra-setup`; the subscriber never publishes, so it cannot disturb a print). Client commands go out on
   `.../web/printer/<mode>/<device>/<type>` and the printer answers on its `printer/public/...` topics, normally as
   `<type>/report` with a `code`. The `drying` command was found exactly this way.
2. **Trigger one thing in the GUI at a time**, and note which `type` / `action` pair appears. Some controls send
   nothing until a state is toggled - choosing a drying material and time only edits the form; the request goes
   out when drying is switched on.
3. **Keep the subscriber alive.** On the whole tree it ended by itself after 18 lines while the GUI connected, so run
   it in a reconnect loop. Never stop it with `pkill -f kobra ...` - that matches the shell running the command too;
   kill by PID.
4. **If the broker does not mirror the command**, sniff instead. The HTTP file upload (port 18910) is unencrypted -
   `tcpdump -i any -s0 -w x.pcap 'host <printer> and port 18910'`. MQTT is TLS 1.3 on 9883 (1883 is closed); start
   the slicer with `SSLKEYLOGFILE=$HOME/keys.log` (it uses GnuTLS; inside its container if it runs in one), capture
   port 9883, and decrypt with
   `tshark -r x.pcap -o tls.keylog_file:$HOME/keys.log -Y 'mqtt.msgtype == 3' -T fields -e mqtt.topic -e mqtt.msg`.
   `strings` on the slicer's libraries is useless: the field names are assembled at run time.
5. **Compare like with like.** To compare a start payload, load *your own finished gcode* into the GUI instead of
   letting it slice: a GUI project carries other values (z-offset, first-layer width and height, filament) and the
   first layer fails with them. Abort when the payload has gone out.
6. **Turn the capture into a subcommand** of `kobra` (it only needs the MQTT connection): put the payload shape in
   the docstring (`kobra help` is generated from it), treat the printer's reply as the verdict and exit non-zero
   when it does not report the state that was asked for, convert slot numbers at the boundary (user 1-4, wire 0-3),
   and test on a safe state with the panel in view.

## Probing for commands, and protocol quirks

**Do not probe for MQTT types by guessing names.**

`kobra raw <type>` puts the type straight into the **topic**:

```
anycubic/anycubicCloud/v1/web/printer/<mode>/<device>/<type>
```

An invented type name is therefore not a harmless no-op - it publishes on a real topic, and some of those are wired
to printer functions.

A reply proves nothing either way: the printer does not answer unknown requests at all, and what `kobra raw` prints
is simply the reports it broadcasts anyway - an invented type like `blafasel` returns a `print/report` too. Read the
reply's `"type"` field before concluding anything; if it does not match what was asked, the request was ignored.

## "Downloading firmware" on the panel: send X-File-Length

The upload (HTTP POST to port 18910) makes the panel show **"Downloading firmware, please wait ... N%"** - a
mislabelled progress bar for the file transfer. **The cure is the `X-File-Length` header**, which `kobra-print`
sends.

Without it the printer never learns how big the file is, cannot finish its progress calculation, and leaves the
display standing. The message then survives every following print until the printer is restarted. With the header
the upload completes and the panel returns to its normal menu.

Isolated by sending one command at a time and checking the panel after each: `kobra status` and `kobra slots` leave
it clean; the message appears the moment the file is uploaded, even with `--no-start`, so `print/start` and its
`anycubic.com` url field are not involved. The number restarts at 0% with every upload and is never reset
afterwards, so 1%, 2% and 98% were all seen, none of them related to print progress.

### Smaller quirks

 * Upload uses the form field **`gcode`**. `file` returns `19007 Invalid gcode`.
 * Start requires **`md5`, `filesize` and `filetype: 1`**. Missing any gives `10105 下载失败 (download failed)`,
   which looks like a path problem but is not.
 * The printer answers only when asked; an idle wildcard subscription stays silent. Subscribe to the reply topic
   **before** publishing the request.
 * `tempature` and `peripherie` are misspelled in the firmware - reproduce the typos exactly.
 * Plain `mosquitto_sub`/`_pub` cannot talk to the printer (its server certificate is for client use only, and without
   `--cafile` mosquitto sends the login in clear text). Use **`kobra mqtt sub|pub`**: it goes through the bridge on
   `127.0.0.1:1884`, or starts a temporary one. It passes the credentials via a private config file, never `-P` on
   the command line. `{PUB}`/`{CMD}` in the arguments expand to the topic prefixes. `kobra` itself needs no bridge.
 * Do not write `~/.config/mosquitto_{sub,pub}`: as global defaults they would send every plain `mosquitto_sub` to the
   printer instead of the user's own broker.
 * A multi-material job names every slot it uses in `ams_settings.ams_box_mapping`, one entry per slot with
   `paint_index` = `ams_index` = the 0-based slot; the gcode's tool `Tn` is slot n+1 (`kobra-3mf` builds the project
   that way).
 * **ACE slot status** (`multiColorBox/getInfo`, `slots[].status`), observed on firmware 2.7.2.7 and not confirmed by
   the manufacturer: 5 on slots that are ready; 2 on a slot while it is being fed in at the start of a job (the
   slot in the extruder is named by `loaded_slot`); 4 on a slot whose spool had just been swapped, which became 5
   once a print started. So 4 reads as "not yet checked by the ACE", not as "empty". The ACE also lists empty or
   unfed spools as loaded, so a start can be accepted for a slot with nothing behind it.

### Worked example: `kobra dry`

How it works, for anyone extending it. The GUI's "activate drying" toggle sends nothing until it is toggled;
choosing material and time only changes the form. Captured by subscribing to `anycubic/anycubicCloud/v1/#` while it
was used, the request is `multiColorBox` / `setDry`, on the **web** request topic like every other command:

```json
{"type":"multiColorBox","action":"setDry","timestamp":..., "msgid":"<uuid>",
 "data":{"multi_color_box":[{"id":0,"drying_status":
   {"status":1,"target_temp":50,"duration":120}}]}}
```

Stopping sends `{"status":0}` alone. The printer answers on `multiColorBox/report` with `code 200` and echoes the new
`drying_status`, adding `remain_time` and `humidity`; afterwards it also pushes `autoUpdateDryStatus` reports as the
state changes. **`duration` and `remain_time` are both in minutes** (120 and 120 right after a 2 h start). `kobra dry`
treats the reply as the verdict and exits non-zero if the box does not report the state that was asked for.

## Multi-material jobs

The firmware swaps the filament when it reads `Tn`; the slicer's gcode sets the new temperature right after it with
a plain `M104` (no wait) and then wipes on the prime tower. The old filament is therefore still in the nozzle while
the temperature changes.

**Do not change between filaments whose nozzle temperature ranges do not overlap.** Observed: a four-colour plate
with three PETG (265 C) and one PLA+ (235 C) printed the first two PETG colours and clogged (`11518 Filament is
stuck`) at the change to PLA+; the nozzle stayed blocked, and a following three-PETG plate stopped at its first
extrusion. The likely mechanism is that the nozzle cools before the PETG is out, and 235 C cannot move PETG through
a hardened nozzle that needs 265 C; the opposite direction (PLA into a nozzle heated for PETG) is expected to cook the
new filament in the hotend. This is the maintainer's reading of the evidence, not a measurement.
`kobra-print` therefore reads `nozzle_temperature_range_low/high` from the gcode's own config block and checks every
real tool change in order; two ranges that do not overlap in more than a point are refused unless
`--allow-temp-mismatch` is given. `kobra-slice` runs the same check (`kobra-print --check`) on its result. The ranges
are the profiles' (PETG 240-280 / 250-265 / 250-280, PLA+ 190-240 on the test machine).

The flush volume is a second knob: `kobra-3mf` sets `flush_multiplier` from the GUI's setting (0.3), which keeps a
four-colour plate from using more than half its filament on the tower; whether that is enough purge between different
materials is untested.

## The logger and the status cache

`kobra-logger` also keeps a **last-seen cache** (`~/.config/kobra/last_seen.json`, one entry per MQTT topic,
overwritten every time - not history, just "what did we last see"). Plain `kobra status` reads from it when fresher
than 5s (a cache hit is ~40ms vs. ~300ms+ for a live query) and falls back to the live-query path otherwise, so it is
always correct even if `kobra-logger` is down. `kobra status <topic>` generalizes this to *anything* the printer has
broadcast - e.g. `kobra status multicolorbox` - matched as a substring against the raw MQTT topic or the message's
own `type`, dumping the raw JSON with its age so you can judge staleness yourself.

**Never trust `kobra status multicolorbox` (or any cached topic) for current filament/slot state - always use
`kobra slots`, which queries live every time and was deliberately never wired to this cache.** `kobra-logger` only
actively polls `info`; it never polls `multiColorBox`, so that cache entry is whatever the last *unrelated* client's
query happened to leave behind, with unpredictable freshness. And more fundamentally: a momentary physical event
(filament pulled and reinserted within a few seconds, mid-print) left **zero trace anywhere** - not in
`events.jsonl`, not in the cache - because nothing was polling that specific signal at that moment. A live query
afterward only shows the settled state, not that a disturbance happened.

The printer does **not** push `info/report` spontaneously - only in reply to an explicit query from some client. So
`kobra-logger` polls `info` itself every 2s to keep the cache meaningfully fresh. Do not "simplify away" that poll
loop - without it this whole cache mostly doesn't fire.

The message envelope has a trap worth knowing if touching this code: the top-level `state` field (`m["state"]`) is
message-delivery status (`"done"`/`"success"`) - it is **not** printer or job state. Printer state
(`free`/`busy`/`preheating`/`auto_leveling`) lives at `data.state`; job state (`printing`/`paused`/...) is nested one
level deeper at `data.project.state`.

## Measuring the speed modes

The mode multiplies every feedrate in the gcode: quiet 0.51, standard 1.00, sport 1.30. Mode 4 (`ludicrous`) is
accepted and echoed back but has no effect (1.006), and the touchscreen cannot select it, so it looks like an
unimplemented protocol value. **Do not promise a speed-up from it.**

**How it was measured, because the method is the reusable part.** A purpose built frame - 100 x 100 mm outer, 1.7 mm
wall, four perimeters, no infill and no top or bottom - makes **every layer geometrically identical** (1966 mm of
path, 52.7 s predicted, zero variation from layer 3 to 49). The ratio of two layer times is then the ratio of the two
modes and nothing else: acceleration, corner slowdown and minimum layer time all cancel instead of being estimated.
Blocks of seven layers per mode, with **standard interleaved between every one** so drift over the run is visible
rather than mistaken for an effect - the three control blocks agreed to 1.3 %, which is what makes the rest
trustworthy.

Two things to get right if repeating it:

 * **Slice slow enough that flow is never the limit**, or the measurement is of the hotend rather than the mode. At
   40 mm/s base and 0.42 x 0.2 mm lines that is 3.36 mm3/s, and even a hypothetical 2x mode stays at 6.7 against a
   profile ceiling of 10. At a 60 mm/s base, 2x would have hit 10.08 - exactly the ceiling.
 * **Record the mode the printer reports, not the one requested**, or "did not apply" cannot be told from "applies
   but does nothing" without a separate readback afterwards.

Single layers scatter by ~12 % because `kobra status` can serve a cache up to 5 s stale; block means over six layers
are unaffected.

**The prediction error is geometry-dependent.** The naive path-over-feedrate sum was within 1.3 % on the frame (49.25 s
against 49.9), where a +7 % acceleration surcharge makes it *worse* - while on a dense first layer the same surcharge
was right (66.6 against 67.0). One constant cannot serve both, which is the argument for keeping the stall budget's
generous flat margin instead of pretending to precision.

## Slicer profiles

`kobra-slice` and `kobra-3mf` work on the slicer's user profiles, which are **sparse overlays**: a JSON file with an
`inherits` key naming a system profile, plus only the keys that differ. `kobra-slice` resolves the chain and patches a
copy per run; the originals are never touched.

 * The slicer files user profiles under `~/.config/AnycubicSlicerNext/user/<account id>/`, where the id is the
   Anycubic cloud user id, or `default` when signed out - and one machine can carry both. `kobra-slice` walks every
   directory under `user/`, contributing each account's overlay directory and its `base/` before moving to the next,
   sorted so that which account wins is at least repeatable. Never hard-code one id.
 * The GUI loads profiles **at startup** and writes its whole state back **on exit**; it does not re-read a file that
   changed on disk, and a later save can overwrite your edit. Edit profile files with the GUI closed.
 * `AnycubicSlicerNext.conf` contains the cloud login token (`anycubic_cloud.access_token`). Strip that key before
   the file goes into a backup or a bug report.
 * The GUI remembers one filament and process selection per machine profile (`anycubic_presets`); a new project starts
   from `presets.machine`, which is whatever was last selected.

### Rebuilding vanished profiles

User profiles have disappeared more than once (after slicer updates and sign-in changes), and the recovery works:
resolve the system `inherits` chain of the matching system profile, diff every key against the `; key = value` block
of a gcode that profile produced, and write the differing keys back as a **sparse user overlay** with
`"inherits": "<system profile>"` and `"from": "User"` (plus a `.info` file next to it). A lost filament profile can be
rebuilt from **either** of two backups:

* **a gcode it produced** - the config block at the end carries all ~520 settings as `; key = value`;
* **a 3MF project** - `Metadata/project_settings.config` inside the .3mf is the same complete config as JSON, one
  array entry per slot, and old projects reach further back than any gcode still on disk.

So **keep one good gcode or 3MF per filament** - either is a complete backup of the profile. Check the profile line
`kobra-slice` echoes before a print; if it names a `- Kopieren` ("copy") profile, the real one is missing.
`kobra-selftest record` also saves a copy of the profile folder.

## After a firmware or slicer update

`kobra-selftest record` before, `kobra-selftest check` after. It compares the shape of every reply (key paths and
types), the topics the printer publishes, the upload and stream URLs, whether each tool still starts and whether the
slicer profiles are still there. It is read-only. `kobra-selftest checklist` lists what must be tried by hand because
it moves or heats something: upload and start, speed, drying, a multi-material job.

An idle printer answers `info` with `project: null`, so record a second baseline during a print to capture the fields
of a running job.
