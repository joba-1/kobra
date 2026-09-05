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
| `kobra` | status, watch, slots, camera, snapshot, stream, speed, pause/resume/stop, move/home/service, log, why |
| `kobra-slice` | STL → gcode via AnycubicSlicerNext, driven by profile patching |
| `kobra-print` | upload + start, slot mapping, bed-mesh decision, timelapse |
| `kobra-setup` | extract the mTLS credentials from the slicer config (run once) |
| `kobra-ask` | one raw MQTT request/response, for protocol work |
| `kobra-logger` | systemd user service: subscribe 24/7, log every state change and fault |
| `kobra-watch.py` | watch one print start to finish, mail on fault/pause/stall |
| `systemd/` | user units for `kobra-bridge` and `kobra-logger` |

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
of the finished gcode and says explicitly when a request did not take. This is
not paranoia: `initial_layer_speed = 30` was measured being ignored outright
(2026-09-06), the slicer emitting 45 mm/s regardless — which is why the
start-layer speed is capped in the gcode instead.

**The printer only answers when asked.** It never pushes `info/report`
spontaneously, and fault reasons are broadcast rather than queryable. That is
what `kobra-logger` exists for: a fault nobody was listening for is otherwise
lost, so it stays subscribed and appends to `~/.config/kobra/events.jsonl`.

Operating knowledge that is about *this machine* rather than the code — bed
shape, calibrated z-offset, filament profiles, failure codes — lives on the
`SkillKobra` wiki page, not here.

## Provenance

Reconstructed on **job6** on 2026-09-06 from the deployed copies in `~/bin`,
because the original repository (`/data/joachim/git/kobra` on **job7**, local
and without a remote) was unreachable — job7 was powered off. The job7 history
is therefore **not** in this repository. If that history is wanted, it has to
be grafted on from job7 once it is back; until then treat this as the start of
the line and job7's copy as superseded, or the two will drift apart for good.
