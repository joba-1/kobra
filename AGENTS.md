# AGENTS.md - working on the kobra tools

For anyone (human or AI agent) changing this repository: the tools that slice, print and watch on the Anycubic
Kobra S1. `README.md` explains what each tool does, the architecture and the design notes; this file holds the
working knowledge that is easy to lose: where new code goes, how the repo is deployed, how to find out what the
printer understands, and the protocol quirks found along the way.

**Operating the printer** (settings, calibration, fault handling) is a different job and lives in the `kobra` skill
(wiki page `SkillKobra`), not here. The protocol reference and credential setup are on the wiki page
`KobraLanControl`.

Several sections below were moved here unchanged from the skill page on 2026-10-05; "this page" in them means
that page (`SKILL.md`).

## Where new code goes

There is **one** program that talks to the printer, and a handful of programs
next to it. `kobra` is the wire: MQTT over mTLS, one subcommand per request,
no dependency beyond the Python standard library. Everything that needs
something else — the slicer, OpenSCAD, a mail transport, a long wait — is its
own executable in `~/bin`, not a subcommand.

Keep it that way, and put a new thing where the rule says:

 * **A different dependency means a different program.** `kobra-slice` and
   `kobra-3mf` need AnycubicSlicerNext, `kobra-dimcal` needs OpenSCAD,
   `kobra-mail-shots` needs `send-mail.py`. Folding any of them into `kobra`
   would mean `kobra status` fails on a machine that only wants to look at the
   printer.
 * **A different lifetime means a different program.** `kobra` answers and
   exits. `kobra-logger` runs forever as a service, `kobra-watch.py` for the
   length of a print, `kobra-mail-shots` for the length of a snapshot series.
   Mixing lifetimes in one entry point is how a status query ends up blocking
   for an hour.
 * **Everything else belongs inside `kobra`.** If it only needs the MQTT
   connection, it goes in and gets the shared helpers — the status cache, the
   speed-mode names, the slot numbering. `kobra speed --window` is the worked
   example: as a separate script it had to re-parse `kobra status` with `sed`.
 * **Scripts call each other by name, not by copy.** `kobra-watch.py` shells
   out to `kobra-mail-shots` for its layer-2 series and its periodic sign of
   life; `kobra-print` shells out to `kobra speed` rather than opening a second
   MQTT connection. A second implementation of the same query is a second thing
   to keep correct. The one place `kobra-watch.py` takes the frame itself -
   `kobra snapshot`, for an alert and for the finished plate - is not a copy but
   a different job: that picture has to arrive in the *same* mail as the text it
   belongs to, and a detached series cannot do that (until 2026-09-14 it tried,
   and every print ended as two mails minutes apart). The other deliberate
   exception is the connection code in `kobra-logger`, duplicated from `kobra`
   because these are standalone scripts, not a package.

## The repository

**`git@github.com:joba-1/kobra`** (private), working copies at
`/home/joachim/git/kobra` on job6 and `/data/joachim/git/kobra` on job7.
Deploy as with any change here — edit in the repo, `cp` to `~/bin/` (or
`~/.config/systemd/user/` for units), `chmod +x`, restart the affected
service. Note `dimcal.scad` must be deployed alongside `kobra-dimcal`; it is
loaded from the script's own directory.

The repo is the source of truth; `~/bin` is a deployment, not the other way
round — always diff the running copy into the repo before editing if there is
any chance it has drifted.

> **The drift already happened twice, so take that warning literally.**
>
> On 2026-09-06 the repo was rebuilt on job6 from `~/bin`, because job7 was
> powered off and a source of truth that is unreachable whenever a machine is
> off is not one. The job7 history did not come along, and that copy — local,
> **without a remote** — kept being edited anyway. For three days there were
> two repositories with disjoint histories and neither knew about the other:
> the per-layer stall budget and the speed-mode warning lived only on job6,
> `kobra-3mf`, `kobra-profiles` and the whole multi-material path only on
> job7.
>
> Both histories were joined on 2026-09-09 with
> `--allow-unrelated-histories`, taking job7's tree because it was the newer
> for every shared file. **There is one repository now.** A working copy
> without an `origin` is what caused this, so give any new copy its remote
> before editing it, and prefer `git fetch` over copying files between hosts.
>
> The same drift reaches this page: job6's `~/bin/kobra` was once 460 lines
> ahead of the copy embedded here, so a `skill-sync` run would have
> **downgraded** job6. Whenever the script sections below are updated, diff
> them against the repo first and take the newer.

**There is no standing review requirement.** `/code-review` runs when the
operator asks for it, and not otherwise.

This replaces a rule that stood here from 2026-08-27 to 2026-09-11 demanding a
review before every commit. The operator read it, did not recognise it, and
asked where it came from. It came from here: version 29 of this page, stamped
`trac-admin` - that is, written by a session of this assistant through the
skill tooling. The page history settles it, since `SkillKobra` carries no
version authored by `joachim` while over a thousand of them exist elsewhere on
this wiki. **An assistant does not get to write obligations into the operator's
own documentation**, however well-meant; a recommendation with its evidence is
the most that belongs here.

And the evidence is worth keeping, as a reason to *offer* a review rather than
to require one: the review that prompted the rule, on the first `kobra-logger`
cut (2026-08-24), found a real log-rotation race and a reconnect bug that
manual testing had missed. So it earns its keep on a change involving
concurrency, reconnect logic or anything else where the failure only shows up
under timing - worth suggesting there, and worth skipping on a fifteen-line
edit.

### Deploying to the skill

The skill is deployed from the wiki page `SkillKobra`, never from this repo: the page body carries `SKILL.md`,
`references/*.md` and a `scripts/*` copy of every tool, each as a `=== \`path\` ===` block with `{{{ }}}`, and
`deploy-skill` writes them under `~/.claude/skills/kobra/` (hourly via `sync-skills.sh`). So a change to a tool
reaches the other hosts only when its block on the page is updated too - `attach-skill` does not publish.
Diff the repo against the page block before editing either, and verify a change by deleting the local file and
running `deploy-skill`.

## Finding new printer commands by tracing the GUI

The slicer GUI and the touchscreen know commands `kobra` does not. The GUI is the reference client: do the action
there, read what it sends.

1. **Watch the whole topic tree, read-only.** `kobra mqtt sub -t 'anycubic/anycubicCloud/v1/#' -v` (credentials from
   `kobra-setup`; the subscriber never publishes, so it cannot disturb a print). Client commands go out on
   `.../web/printer/<mode>/<device>/<type>` and the printer answers on its `printer/public/...` topics, normally as
   `<type>/report` with a `code`. The `drying` command was found exactly this way (2026-10-05).
2. **Trigger one thing in the GUI at a time**, and note which `type` / `action` pair appears. Some controls send
   nothing until a state is toggled - choosing a drying material and time only edits the form; the request goes
   out when drying is switched on.
3. **Keep the subscriber alive.** On the whole tree it ended by itself after 18 lines while the GUI connected, so run
   it in a reconnect loop. Never stop it with `pkill -f kobra ...` - that matches the shell running the command too;
   kill by PID.
4. **If the broker does not mirror the command** (the older capture doubted it would): sniff instead. The HTTP file
   upload (port 18910) is unencrypted - `tcpdump -i any -s0 -w x.pcap 'host <printer> and port 18910'`. MQTT is TLS 1.3
   on 9883 (1883 is closed); start the slicer with `SSLKEYLOGFILE=$HOME/keys.log` (it uses GnuTLS) inside the distrobox
   (`distrobox enter ubuntu-nvidia -- env SSLKEYLOGFILE=... AnycubicSlicerNext`), capture port 9883, and decrypt with
   `tshark -r x.pcap -o tls.keylog_file:$HOME/keys.log -Y 'mqtt.msgtype == 3' -T fields -e mqtt.topic -e mqtt.msg`.
   `strings` on the slicer's libraries is useless: the field names are assembled at run time.
5. **Compare like with like.** To compare a start payload, load *your own finished gcode* into the GUI instead of
   letting it slice: a GUI project carries other values (z-offset, first-layer width and height, filament) and the
   first layer fails with them. Abort when the payload has gone out. The 2026-08-21 capture notes
   (`~/Nextcloud/Documents/3d/RadiatorFan-GUI-Mitschnitt.md`, with `~/capture_start.py` and `~/vergleich_start.py` on
   job6, which are not in this repo) are the worked example.
6. **Turn the capture into a subcommand** of `kobra` (it only needs the MQTT connection): put the payload shape in
   the docstring (`kobra help` is generated from it), treat the printer's reply as the verdict and exit non-zero
   when it does not report the state that was asked for, convert slot numbers at the boundary (user 1-4, wire 0-3),
   and test on a safe state with the panel in view. Then add the type to the wiki page `KobraLanControl` ("Known
   types") and the operating text to the skill.

## Probing for commands, and protocol quirks

**Do not probe for MQTT types by guessing names.**

`kobra raw <type>` puts the type straight into the **topic**:

```
anycubic/anycubicCloud/v1/web/printer/<mode>/<device>/<type>
```

An invented type name is therefore not a harmless no-op - it publishes
on a real topic, and some of those are wired to printer functions.

A reply proves nothing either way: the printer does not answer unknown
requests at all, and what `kobra raw` prints is simply the reports it
broadcasts anyway - an invented type like `blafasel` returns a
`print/report` too. Read the reply's `"type"` field before concluding
anything; if it does not match what was asked, the request was ignored.

## "Downloading firmware" on the panel: send X-File-Length

The upload (HTTP POST to port 18910) makes the panel show
**"Downloading firmware, please wait ... N%"** - a mislabelled progress
bar for the file transfer. **The cure is the `X-File-Length` header**,
which `kobra-print` now sends.

Without it the printer never learns how big the file is, cannot finish
its progress calculation, and leaves the display standing. The message
then survives every following print until the printer is restarted.
With the header the upload completes and the panel returns to its
normal menu.

Isolated 2026-08-23 by sending one command at a time and checking the
panel after each. `kobra status` and `kobra slots` leave it clean; the
message appears the moment the file is uploaded, even with
`--no-start`, so `print/start` and its `anycubic.com` url field are not
involved. A repeat upload carrying the GUI's headers cleared the panel
again, which pinned it to `X-File-Length`.

The earlier appearances were confusing because the number restarts at
0% with every upload and is never reset afterwards - 1%, 2% and 98%
were all seen, none of them related to print progress.

### Smaller quirks

 * Upload uses the form field **`gcode`**. `file` returns `19007 Invalid gcode`.
 * Start requires **`md5`, `filesize` and `filetype: 1`**. Missing any gives
   `10105 下载失败 (download failed)`, which looks like a path problem but is not.
 * The printer answers only when asked; an idle wildcard subscription stays
   silent. Subscribe to the reply topic **before** publishing the request.
 * `tempature` and `peripherie` are misspelled in the firmware — reproduce the
   typos exactly.
 * Plain `mosquitto_sub`/`_pub` cannot talk to the printer (its server
   certificate is for client use only, and without `--cafile` mosquitto sends
   the login in clear text). Use **`kobra mqtt sub|pub`**: it goes through the
   bridge on `127.0.0.1:1884`, or starts a temporary one. It passes the
   credentials via a private config file, never `-P` on the command line.
   `{PUB}`/`{CMD}` in the arguments expand to the topic prefixes. `kobra` itself
   needs no bridge.
 * `~/.config/mosquitto_{sub,pub}` are **no longer** written: as global defaults
   they sent every plain `mosquitto_sub` to the printer instead of the house
   broker. `kobra-setup` moves old ones to `~/.config/kobra/old-*`.

### Worked example: `kobra dry`

How it works, for anyone extending it. The GUI's "activate drying" toggle sends
nothing until it is toggled; choosing material and time only changes the form.
Captured by subscribing to `anycubic/anycubicCloud/v1/#` while it was used, the
request is `multiColorBox` / `setDry`, on the **web** request topic like every
other command:

```json
{"type":"multiColorBox","action":"setDry","timestamp":..., "msgid":"<uuid>",
 "data":{"multi_color_box":[{"id":0,"drying_status":
   {"status":1,"target_temp":50,"duration":120}}]}}
```

Stopping sends `{"status":0}` alone. The printer answers on
`multiColorBox/report` with `code 200` and echoes the new `drying_status`,
adding `remain_time` and `humidity`; afterwards it also pushes
`autoUpdateDryStatus` reports as the state changes. **`duration` and
`remain_time` are both in minutes** - `kobra slots` labelled the latter seconds
until this was checked (120 and 120 right after a 2 h start; 720 and 712 in an
older capture). `kobra dry` treats the reply as the verdict and exits non-zero
if the box does not report the state that was asked for.


> If a capture is repeated: a `kobra mqtt sub` on the whole topic tree ended on
> its own after 18 lines while the GUI was connecting, so it was wrapped in a
> reconnect loop on job6. And do not stop it with `pkill -f kobra ...`, which
> also matches the shell running the command - kill by PID.

## The logger and the status cache

`kobra-logger` also keeps a **last-seen cache** (`~/.config/kobra/last_seen.json`,
one entry per MQTT topic, overwritten every time — not history, just "what did
we last see"). Plain `kobra status` reads from it when fresher than 5s
(usually true — a cache hit is ~40ms vs. ~300ms+ for a live query) and falls
back to the old live-query path otherwise, so it is always correct even if
`kobra-logger` is down. `kobra status <topic>` generalizes this to *anything*
the printer has broadcast — e.g. `kobra status multicolorbox` — matched as a
substring against the raw MQTT topic or the message's own `type` (the same
type names `kobra raw` takes), dumping the raw JSON with its age so you can
judge staleness yourself.

**Never trust `kobra status multicolorbox` (or any cached topic) for current
filament/slot state — always use `kobra slots`, which queries live every
time and was deliberately never wired to this cache.** Two reasons, found
2026-08-24: `kobra-logger` only actively polls `info` (for the default
`kobra status` fast path); it never polls `multiColorBox`, so that cache
entry is whatever the last *unrelated* client's query happened to leave
behind — potentially ages old, and observed to update on its own right after
a print stopped even though nobody ran `kobra slots`, so its freshness is
not just "possibly stale" but unpredictable. And more fundamentally: a
momentary physical event (filament pulled and reinserted within a few
seconds, mid-print) left **zero trace anywhere** — not in `events.jsonl`,
not in the cache — because nothing was polling that specific signal at that
moment. A live query afterward only shows the settled state, not that a
disturbance happened; the same limitation `kobra-logger` was built to solve
for print faults applies to any other signal nobody is specifically watching
in real time.

The printer does **not** push `info/report` spontaneously — only in reply to
an explicit query from some client (verified empirically: it went stale 40+s
with `kobra-logger` running and nobody asking). So `kobra-logger` polls
`info` itself every 2s to keep the cache meaningfully fresh. Do not "simplify
away" that poll loop — without it this whole cache mostly doesn't fire.

The message envelope has a trap worth knowing if touching this code: the
top-level `state` field (`m["state"]`) is message-delivery status
(`"done"`/`"success"`) — it is **not** printer or job state. Printer state
(`free`/`busy`/`preheating`/`auto_leveling`) lives at `data.state`; job state
(`printing`/`paused`/...) is nested one level deeper at `data.project.state`.

## Measuring the speed modes

> An earlier reading of this page concluded the *label* had to be wrong, on the
> grounds that a "ludicrous" slower than "sport" makes no sense. That was a
> reasonable guess and it was wrong; the panel evidence arrived afterwards. The
> name stays - it simply has no effect. **Do not promise a speed-up from it.**

**How it was measured, because the method is the reusable part.** A purpose
built frame - 100 x 100 mm outer, 1.7 mm wall, four perimeters, no infill and
no top or bottom - makes **every layer geometrically identical** (1966 mm of
path, 52.7 s predicted, zero variation from layer 3 to 49). The ratio of two
layer times is then the ratio of the two modes and nothing else: acceleration,
corner slowdown and minimum layer time all cancel instead of being estimated.
Blocks of seven layers per mode, with **standard interleaved between every
one** so drift over the run is visible rather than mistaken for an effect -
the three control blocks came out 50.7 / 49.5 / 49.6 s, agreeing to 1.3 %,
which is what makes the rest trustworthy.

Two things to get right if repeating it:

 * **Slice slow enough that flow is never the limit**, or the measurement is
   of the hotend rather than the mode. At 40 mm/s base and 0.42 x 0.2 mm lines
   that is 3.36 mm3/s, and even a hypothetical 2x mode stays at 6.7 against
   the profile's ceiling of 10. At a 60 mm/s base, 2x would have hit 10.08 -
   exactly the ceiling.
 * **Record the mode the printer reports, not the one requested.** This run
   logged the request, so when mode 4 came out equal to standard there was no
   way to tell "did not apply" from "applies but does nothing" without a
   separate readback afterwards. The same rule as everywhere else here, and it
   was still missed.

Single layers scatter by ~12 % because `kobra status` can serve a cache up to
5 s stale; block means over six layers are unaffected.

**The prediction error is geometry-dependent.** The naive path-over-feedrate
sum was within 1.3 % here (49.25 s against 49.9), where the +7 % acceleration
surcharge makes it *worse* - while on the WallboxDeckel's dense first layer
the same surcharge was right (66.6 against 67.0). Long straight runs against a
densely filled area. One constant cannot serve both, which is the argument for
keeping the stall budget's generous flat margin instead of pretending to
precision.

## Rebuilding vanished slicer profiles


**It happened again on 2026-09-04**, and this time only `joba cyan`
survived — every PETG profile was gone. Expect this to recur; the recovery
below works and takes a few minutes. Concretely: resolve the system
`inherits` chain of the matching system profile, diff every key against the
`; key = value` block of a gcode that profile produced, and write the
differing keys back as a **sparse user overlay** with
`"inherits": "<system profile>"` and `"from": "User"` (plus a `.info` file
next to it). `joba weiss` came back that way from `RadiatorFanGuard.gcode`,
and `joba schwarz` (black PETG, slot 2) was created from the same values:
265 C nozzle, 75 C bed, flow 1.0, retraction 1.2 mm at 45 mm/s.

**2026-08-22: the user profiles vanished.** Between two prints on the same
day only two stale January profiles were left (`... - Kopieren`). All four
filament profiles above and the `joba hardened` machine profile were gone,
and `kobra-slice` reported `no filament profile matching ...`.

**Two corrections, 2026-09-05:**

* The profile directory does **not** switch from `user/579964/` to
  `user/default/`. Both exist side by side, and which one is populated is a
  per-host thing: job6 has `579964` holding every profile and an empty
  `default`, job7 has only `default` with the three `- Kopieren` leftovers.
* This page listed the `kobra-slice` fix as applied. It **was not**, for two
  weeks. `user/579964` stayed hard-coded until `f9fabf0` on 2026-09-05, so
  every `kobra-slice` call on any host but job6 failed outright. A "fix
  applied" line here is not evidence — check the code.

`kobra-slice` now walks every directory under
`~/.config/AnycubicSlicerNext/user/`, contributing each account's overlay
directory and its `base/` before moving to the next, sorted so that which
account wins is at least repeatable.

A lost filament profile can be rebuilt from **either** of two backups:

* **a gcode it produced** — the config block at the end carries all ~520
  settings as `; key = value`. `joba weiss` came back this way from
  `cad/RadiatorFanGuard.gcode` (265 C nozzle, 75 C bed).
* **a 3MF project** — `Metadata/project_settings.config` inside the .3mf is
  the same complete config as JSON, one array entry per slot, and the
  projects under `~/Nextcloud/Documents/3d/` reach further back than any
  gcode still on disk. The vanished `Anycubic PLA+ cyan @Anycubic Kobra S1`
  was reconstructed from `WallboxDeckel.3mf` (2026-04-10) on 2026-09-05:
  235 C, flow 0.98, max volumetric 12, PA 0.035. Every other 3MF and gcode
  agreed — which is how it was established that cyan never carried a flow
  calibration at all, only a raised temperature.

So **keep one good gcode or 3MF per filament** — either is a complete backup
of the profile. Check the profile line `kobra-slice` echoes before a print;
if it names a `- Kopieren` profile, the real one is missing (those carry
100 C bed).
