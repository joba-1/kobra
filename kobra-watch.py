#!/usr/bin/env python3
"""Watch a Kobra print from start to finish and mail on trouble.

Generalised from kobra-watch-wallboxdeckel.py (2026-09-04). That version had the
job name and all four timeouts hard-coded, so every print needed a fresh copy.

Covers the whole job, not just layer 1 - a 11519 'Filament is tangled' pause hit
2026-09-04 nearly four minutes after a layer-1-only version had already exited.

Alerts on: any fault broadcast, a self-pause, a job that ends early, an over-long
init or first layer, and a layer counter that stops advancing.
Exits quietly when the print completes.

  kobra-watch.py --label "Spulen-Gleitring" --init-max 20 --l1-max 15 \\
                 --stall-max 12 --l1-shots 4
"""
import argparse, datetime, json, os, re, subprocess, sys, time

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
ap.add_argument("--l1-shots", type=int, default=0, metavar="N",
                help="take N chamber snapshots during layer 1 and mail them "
                     "once layer 2 starts (0 = off)")
ap.add_argument("--job", default="", help="gcode name, logged only")
a = ap.parse_args()

INIT_MAX, L1_MAX, STALL_MAX = a.init_max * 60, a.l1_max * 60, a.stall_max * 60
slug = re.sub(r"[^A-Za-z0-9_-]+", "-", a.label).strip("-").lower()
EVENTS = os.path.expanduser("~/.config/kobra/events.jsonl")
MAILER = os.path.expanduser("~/bin/send-mail.py")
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


def snapshot(tag):
    """Best-effort chamber snapshot. Returns a path, or None."""
    p = "/tmp/kobra-%s-%s.jpg" % (tag, time.strftime("%Y%m%d-%H%M%S"))
    try:
        run(["kobra", "snapshot", p])
        return p if os.path.exists(p) else None
    except Exception as e:
        log("snapshot failed: %s" % e)
        return None


def send_mail(subject, body, attach=()):
    """Mail, guarded end to end. Never raises, returns True on delivery.

    Callers run at the exact moment the watchdog must not die. send-mail.py is
    deployed per host and is simply absent on some, so an unguarded call here
    would raise out of the poll loop and leave the print with no watcher and no
    log line. The return code is checked too: a bad SMTP password would other-
    wise leave a log claiming an alert was delivered when none was.
    """
    args = []
    for p in attach:
        if p and os.path.exists(p):
            args += ["--attach", p]
    try:
        r = subprocess.run([MAILER, subject] + args, input=body, text=True, timeout=180)
        ok = r.returncode == 0
        log(("MAILED: " if ok else "MAIL FAILED rc=%d: " % r.returncode) + subject)
        return ok
    except Exception as e:
        log("MAIL FAILED (%s): %s" % (e, subject))
        return False


def alert(subject, body):
    shot = snapshot("alert")
    body += "\n\n-- letzte Statusausgabe --\n" + status()
    body += "\n-- letzter Fehler laut kobra last-error --\n" + run(["kobra", "last-error"], 60)
    send_mail(subject, body, [shot])


NOISE = ("device on", "device off")
# 用户发起 = "user initiated": the operator's own pause/stop from panel or CLI.
# 10401 pause, 10601 stop - not faults, and mailing about them is a false alarm.
USER_CODES = (10401, 10601)

T0 = datetime.datetime.now().astimezone()


def _ts(d):
    try:
        return datetime.datetime.fromisoformat(d.get("ts") or "")
    except Exception:
        return None


def fault_events(user):
    """Fault lines logged after this watchdog started.

    Selected by timestamp, not by line index. kobra-logger rewrites
    events.jsonl in place once it passes 5 MB, keeping only the newest half -
    that shifts every index, and an index-based baseline would then silently
    swallow every later fault.

    user=True returns the operator's own pause/stop (USER_CODES), user=False
    the real faults with the device on/off chatter removed.
    """
    out = []
    try:
        with open(EVENTS, errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("kind") != "fault":
                    continue
                ts = _ts(d)
                if ts is None or ts <= T0:
                    continue
                if (d.get("code") in USER_CODES) != user:
                    continue
                if not user and any(n in (d.get("msg") or "") for n in NOISE):
                    continue
                out.append((ts, d))
    except FileNotFoundError:
        pass
    return out


# A 用户发起 code close behind a real fault is the printer reacting to it.
FAULT_ECHO_S = 15


def operator_acted_within(now_dt, seconds):
    """True when the operator themselves paused or stopped, recently.

    The firmware's 用户发起 ("user initiated") label cannot be taken at face
    value. Measured across one day of events (2026-09-04): every one of five
    10401 pauses arrived 5-6 s after a real fault (11519 tangled, 11518
    stuck) - the printer's own reaction, not a person. All three 10601 stops
    stood alone, and the one that could be confirmed was genuinely the
    operator. So a user code that closely follows a real fault is discounted.

    Without this, a self-pause the fault branch happened to miss (a filtered
    or unparseable fault line) would be read as "the operator did it" and
    pass in silence - the one outcome a watchdog must never produce.
    """
    user = fault_events(user=True)
    if not user:
        return False
    ts = user[-1][0]
    real = [r for r, _ in fault_events(user=False)]
    if any(0 <= (ts - r).total_seconds() <= FAULT_ECHO_S for r in real):
        return False
    return (now_dt - ts).total_seconds() <= seconds


t0 = time.time()
printing_since = None
last_layer, last_layer_at, last_total = 0, t0, 0
op_paused = False
l1_shots, l1_tries, l1_mailed = [], 0, False
log("watchdog started label=%s job=%s init=%.0fm l1=%.0fm stall=%.0fm shots=%d"
    % (a.label, a.job or "?", a.init_max, a.l1_max, a.stall_max, a.l1_shots))

while True:
    printer, state, layer, total = parse(status())
    now = time.time()
    now_dt = datetime.datetime.now().astimezone()

    # `kobra status` drops the job/layer block the moment the printer goes free,
    # and yields nothing parseable when the query errors or times out. So layer
    # and total read 0 for reasons that have nothing to do with the print, and
    # every decision below must use the last values seen while the job was live.
    if total:
        last_total = total
    if layer > last_layer:
        last_layer, last_layer_at = layer, now
        if printing_since is None:
            printing_since = now
            log("layer 1 started after %.1f min" % ((now - t0) / 60))

    if l1_shots and last_layer >= 2 and not l1_mailed:
        l1_mailed = True
        send_mail("Kobra: %s - erste Schicht, %d Aufnahmen"
                  % (a.label, len(l1_shots)),
                  "Aufnahmen waehrend der ersten Schicht, zur Beurteilung der "
                  "Bettanhaftung.\n\nEinzelne Bilder sind ueberbelichtet, weil der "
                  "Druckkopf direkt vor der Linse steht - deshalb mehrere: eine "
                  "Aufnahme trifft ihn normalerweise nicht. Das Teil in der Hand "
                  "bleibt trotzdem der Massstab.\n\n" + status(),
                  l1_shots)

    new = fault_events(user=False)
    if new:
        alert("Kobra: Fehler beim %s-Druck (Schicht %d/%d)"
              % (a.label, last_layer, last_total),
              "Der Drucker hat einen Fehler gemeldet:\n\n" +
              "\n".join(json.dumps(d, ensure_ascii=False) for _, d in new))
        sys.exit(1)

    if state == "paused":
        # Decide once on entry and latch. A long operator pause stops
        # re-broadcasting its reason, so re-deciding every poll would start
        # alerting partway through one.
        if not op_paused:
            if operator_acted_within(now_dt, 3 * a.poll + 60):
                log("paused by the operator at layer %d/%d - watching on, no mail"
                    % (last_layer, last_total))
                op_paused = True
            else:
                alert("Kobra: %s-Druck pausiert (Schicht %d/%d)"
                      % (a.label, last_layer, last_total),
                      "Der Drucker hat sich selbst pausiert.")
                sys.exit(1)
        # Keep watching across the pause instead of exiting, or everything after
        # the resume runs unmonitored. Hold the stall timer too - the layer
        # counter cannot advance while the head is parked.
        last_layer_at = now
        time.sleep(a.poll)
        continue
    op_paused = False

    # last_total gates this: without it, starting the watchdog before the print
    # (slicing plus upload easily exceeds the grace period) mails "ended early"
    # for a job that has not begun. A printer that never starts at all is caught
    # by the init deadline below instead.
    if printer == "free" and last_total and now - t0 > 120:
        if operator_acted_within(now_dt, 3 * a.poll + 60):
            log("stopped by the operator at layer %d/%d - no mail"
                % (last_layer, last_total))
            sys.exit(0)
        if last_layer >= last_total - 1:
            log("print finished after %.1f min (layer %d/%d)"
                % ((now - t0) / 60, last_layer, last_total))
            sys.exit(0)
        alert("Kobra: %s-Druck vorzeitig beendet (Schicht %d/%d)"
              % (a.label, last_layer, last_total),
              "Der Drucker ist wieder frei, obwohl der Druck noch nicht fertig war.")
        sys.exit(1)

    if printing_since is None and now - t0 > INIT_MAX:
        alert("Kobra: %s - Initialisierung dauert zu lange" % a.label,
              "Nach %.0f Minuten laeuft immer noch kein Druck (Bed-Mesh/Aufheizen haengt?).\n"
              "printer=%s state=%s layer=%d" % (a.init_max, printer, state, last_layer))
        sys.exit(1)

    if printing_since is not None and last_layer < 2 and now - printing_since > L1_MAX:
        alert("Kobra: %s - erste Schicht dauert zu lange" % a.label,
              "Die erste Schicht laeuft seit %.0f Minuten." % a.l1_max)
        sys.exit(1)

    if last_layer >= 2 and now - last_layer_at > STALL_MAX:
        alert("Kobra: %s - Schichtzaehler steht (Schicht %d/%d)"
              % (a.label, last_layer, last_total),
              "Seit %.0f Minuten keine neue Schicht - der Druck haengt vermutlich."
              % ((now - last_layer_at) / 60))
        sys.exit(1)

    # Ganz am Ende: eine haengende Kamera darf die Fehlererkennung oben nicht
    # verzoegern. Und gezaehlt werden Versuche, nicht Erfolge - sonst bleibt
    # die Bedingung bei scheiternden Aufnahmen dauerhaft wahr und kostet jeden
    # Poll bis zu einen snapshot-Timeout.
    if a.l1_shots and last_layer == 1 and l1_tries < a.l1_shots:
        l1_tries += 1
        shot = snapshot("l1")
        if shot:
            l1_shots.append(shot)

    time.sleep(a.poll)
