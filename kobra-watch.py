#!/usr/bin/env python3
"""Watch a Kobra print from start to finish and mail on trouble.

Generalised from kobra-watch-wallboxdeckel.py (2026-09-04). That version had the
job name and all four timeouts hard-coded, so every print needed a fresh copy.

Covers the whole job, not just layer 1 - a 11519 'Filament is tangled' pause hit
2026-09-04 nearly four minutes after a layer-1-only version had already exited.

Alerts on: any fault broadcast, a self-pause, a job that ends early, an over-long
init or first layer, and a layer counter that stops advancing.
Exits quietly when the print completes.

  kobra-watch.py --label "Spulen-Gleitring" --init-max 20 --l1-max 15 --stall-max 12
"""
import argparse, json, os, re, subprocess, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--label", required=True,
                help="name used in mail subjects and the log file name")
ap.add_argument("--init-max", type=float, default=25,
                help="minutes for mesh+heat-up until layer 1 must have started")
ap.add_argument("--l1-max", type=float, default=50,
                help="minutes the first layer itself may take")
ap.add_argument("--stall-max", type=float, default=45,
                help="minutes the layer counter may stand still")
ap.add_argument("--poll", type=float, default=30, help="seconds between polls")
ap.add_argument("--job", default="", help="gcode name, logged only")
a = ap.parse_args()

INIT_MAX, L1_MAX, STALL_MAX = a.init_max * 60, a.l1_max * 60, a.stall_max * 60
slug = re.sub(r"[^A-Za-z0-9_-]+", "-", a.label).strip("-").lower()
EVENTS = os.path.expanduser("~/.config/kobra/events.jsonl")
LOG = os.path.expanduser("~/.config/kobra/watch-%s.log" % slug)


def log(msg):
    with open(LOG, "a") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")


def run(cmd, timeout=90):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception as e:
        return "ERROR %s" % e


def status():
    return run(["kobra", "status"], 60)


def parse(txt):
    pr = re.search(r"printer:\s*(\S+)", txt)
    st = re.search(r"state:\s*(\S+)", txt)
    ly = re.search(r"layer\s+(\d+)/(\d+)", txt)
    return (pr.group(1) if pr else None,
            st.group(1) if st else None,
            int(ly.group(1)) if ly else 0,
            int(ly.group(2)) if ly else 0)


def alert(subject, body):
    shot = "/tmp/kobra-alert-%s.jpg" % time.strftime("%Y%m%d-%H%M%S")
    args = []
    run(["kobra", "snapshot", shot])
    if os.path.exists(shot):
        args = ["--attach", shot]
    body += "\n\n-- letzte Statusausgabe --\n" + status()
    body += "\n-- letzter Fehler laut kobra last-error --\n" + run(["kobra", "last-error"], 60)
    subprocess.run([os.path.expanduser("~/bin/send-mail.py"), subject] + args,
                   input=body, text=True)
    log("MAILED: " + subject)


NOISE = ("device on", "device off")
# 用户发起 = "user initiated": the operator's own pause/stop from panel or CLI.
# 10401 pause, 10601 stop - not faults, and mailing about them is a false alarm.
USER_CODES = (10401, 10601)


def faults():
    out = []
    try:
        for line in open(EVENTS, errors="replace"):
            try:
                d = json.loads(line)
            except Exception:
                continue
            msg = d.get("msg") or ""
            if d.get("kind") != "fault":
                continue
            if any(n in msg for n in NOISE) or d.get("code") in USER_CODES:
                continue
            out.append(d)
    except FileNotFoundError:
        pass
    return out


t0 = time.time()
base = len(faults())
printing_since = None
last_layer, last_layer_at = 0, t0
log("watchdog started label=%s job=%s init=%.0fm l1=%.0fm stall=%.0fm"
    % (a.label, a.job or "?", a.init_max, a.l1_max, a.stall_max))

while True:
    printer, state, layer, total = parse(status())
    now = time.time()

    new = faults()[base:]
    if new:
        alert("Kobra: Fehler beim %s-Druck (Schicht %d/%d)" % (a.label, layer, total),
              "Der Drucker hat einen Fehler gemeldet:\n\n" +
              "\n".join(json.dumps(f, ensure_ascii=False) for f in new))
        sys.exit(1)

    if state == "paused":
        alert("Kobra: %s-Druck pausiert (Schicht %d/%d)" % (a.label, layer, total),
              "Der Drucker hat sich selbst pausiert.")
        sys.exit(1)

    if layer > last_layer:
        last_layer, last_layer_at = layer, now
        if printing_since is None:
            printing_since = now
            log("layer 1 started after %.1f min" % ((now - t0) / 60))

    if printer == "free" and now - t0 > 120:
        if total and layer >= total - 1:
            log("print finished after %.1f min (layer %d/%d)" % ((now - t0) / 60, layer, total))
            sys.exit(0)
        alert("Kobra: %s-Druck vorzeitig beendet (Schicht %d/%d)" % (a.label, layer, total),
              "Der Drucker ist wieder frei, obwohl der Druck noch nicht fertig war.")
        sys.exit(1)

    if printing_since is None and now - t0 > INIT_MAX:
        alert("Kobra: %s - Initialisierung dauert zu lange" % a.label,
              "Nach %.0f Minuten laeuft immer noch kein Druck (Bed-Mesh/Aufheizen haengt?).\n"
              "printer=%s state=%s layer=%d" % (a.init_max, printer, state, layer))
        sys.exit(1)

    if printing_since is not None and layer < 2 and now - printing_since > L1_MAX:
        alert("Kobra: %s - erste Schicht dauert zu lange" % a.label,
              "Die erste Schicht laeuft seit %.0f Minuten." % a.l1_max)
        sys.exit(1)

    if layer >= 2 and now - last_layer_at > STALL_MAX:
        alert("Kobra: %s - Schichtzaehler steht (Schicht %d/%d)" % (a.label, layer, total),
              "Seit %.0f Minuten keine neue Schicht - der Druck haengt vermutlich."
              % ((now - last_layer_at) / 60))
        sys.exit(1)

    time.sleep(a.poll)
