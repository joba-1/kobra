#!/usr/bin/env python3
"""Watch a Kobra print from start to finish and mail on trouble.

Generalised from kobra-watch-wallboxdeckel.py (2026-09-04). That version had the
job name and all four timeouts hard-coded, so every print needed a fresh copy.

Covers the whole job, not just layer 1 - a 11519 'Filament is tangled' pause hit
2026-09-04 nearly four minutes after a layer-1-only version had already exited.

Alerts on: any fault broadcast, a self-pause, a job that ends early, an over-long
init or first layer, and a layer counter that stops advancing.

**It keeps watching after it alerts** and only stops when the printer goes free.
Until 2026-09-05 every alert exited, which meant a fault the operator cleared at
the machine left the rest of the print unwatched - and silently, since a
finished watchdog mails nothing and its absence is only visible to someone who
thinks to run pgrep. That happened: an 11518 at layer 6 of 22 was mailed, the
operator resumed at the panel, and the last 16 layers ran with nobody watching.
Repeats are held down by a cooldown rather than by quitting, and leaving a
flagged pause sends a short all-clear so the mail thread has an ending.

**One event, one mail.** An alert and the completion each carry their own
picture in their own single mail. Until 2026-09-14 both additionally started a
kobra-mail-shots series that arrived minutes later as a second mail: the same
plate, photographed again while nothing moved, with the status lines repeated.
Two mails for one event are noise, and the one that mattered was buried under
the one that did not.

Exit code: 0 if the print finished with nothing reported, 1 if anything was
alerted, 2 if the watchdog itself crashed (which it mails, because an unnoticed
watchdog death is exactly the failure this tool exists to prevent).

  kobra-watch.py --label "Spulen-Gleitring" --init-max 20 --l1-max 15 \\
                 --stall-max 12 --shots 4
"""
import argparse, datetime, json, os, re, subprocess, sys, time

# Wohin bei Fragen, die ueber die Optionsliste hinausgehen. Jedes Werkzeug
# hier zeigt dieselbe Zeile, damit der Weg zur Doku immer derselbe ist.
EPILOG = "mehr: README.md und AGENTS.md in https://github.com/joba-1/kobra"

ap = argparse.ArgumentParser(epilog=EPILOG)
ap.add_argument("--label", required=True,
                help="name used in mail subjects and the log file name")
ap.add_argument("--init-max", type=float, default=25,
                help="minutes for mesh+heat-up until layer 1 must have started")
ap.add_argument("--l1-max", type=float, default=50,  # nur ohne --gcode
                help="minutes the first layer itself may take")
ap.add_argument("--stall-max", type=float, default=45,
                help="minutes the layer counter may stand still")
ap.add_argument("--poll", type=float, default=30, help="seconds between polls")
ap.add_argument("--shots", type=int, default=0, metavar="N",
                help="mail N chamber snapshots every --shot-every minutes as "
                     "a sign of life. Delegates to kobra-mail-shots, which "
                     "only reads. 0 = off. Alerts and the end of the print are "
                     "NOT covered by this: both carry their own picture in "
                     "their own single mail")
ap.add_argument("--start-shots", type=int, default=3, metavar="N",
                help="snapshots mailed once layer 2 has begun, regardless of "
                     "--shots (default %(default)s, 0 = off). Layer 2 rather "
                     "than layer 1: by then the first layer is finished and "
                     "visible as a whole, which is what tells you whether it "
                     "stuck - a picture taken during layer 1 shows half a "
                     "layer and answers nothing")
ap.add_argument("--done-shots", type=int, default=1, metavar="N",
                help="images of the finished plate in the completion mail "
                     "(default %(default)s, 0 = off), regardless of --shots. "
                     "One is normally enough: at the end the printer stands "
                     "still and the head covers nothing, so a series adds "
                     "frames rather than information. The result is the one "
                     "thing the log cannot show. They travel IN the completion "
                     "mail - until 2026-09-14 they arrived in a second mail "
                     "minutes later, which doubled every print into two mails")
ap.add_argument("--shot-every", type=float, default=30, metavar="MIN",
                help="interval for the periodic sign-of-life mail (default "
                     "%(default)s, needs --shots)")
ap.add_argument("--l1-shots", type=int, default=0, metavar="N",
                help=argparse.SUPPRESS)
ap.add_argument("--job", default="", help="gcode name, logged only")
ap.add_argument("--no-done-mail", action="store_true",
                help="stay silent when the print finishes cleanly. The "
                     "completion mail is ON by default: a run that ends "
                     "without any alert used to send nothing at all, which "
                     "is indistinguishable from a watchdog that died")
ap.add_argument("--gcode", default="", metavar="PATH",
                help="the sliced file, to derive a per-layer stall budget "
                     "from instead of the flat --stall-max. Strongly "
                     "preferred: on a part whose layers range from 0.6 to 78 "
                     "minutes, no single number can be both quiet and useful")
a = ap.parse_args()

if a.l1_shots and not a.shots:      # alter Name der Option, siehe --shots
    a.shots = a.l1_shots

INIT_MAX, L1_MAX, STALL_MAX = a.init_max * 60, a.l1_max * 60, a.stall_max * 60

# Budget for one layer = its own predicted time, plus room. The margin matters
# more than the factor: it is what keeps a 40-second layer from alerting after
# a minute, while still catching a hang in the fast layers within ~10 min
# instead of the 90 a flat threshold would need for this part's slowest layer.
STALL_FACTOR = 1.3
STALL_MARGIN = 10 * 60


def layer_times(path):
    """Predicted seconds per layer, read out of the gcode.

    Sums the XY move lengths over their sticky feedrate - the same replay the
    firmware does - and adds 7 % for acceleration, which the naive sum cannot
    know about. Checked against reality on 2026-09-06: layer 1 of the
    WallboxDeckel was predicted at 66.6 min and took 67.0, an error of 0.6 %.

    Returns [] if the file cannot be read; the caller then falls back to the
    flat --stall-max rather than running with no stall check at all.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\n")
    except OSError:
        return []
    out, x, y, f, t = [], None, None, None, 0.0
    started = False
    for line in lines:
        if line.startswith(";LAYER_CHANGE"):
            if started:
                out.append(t * 1.07)
            started, t = True, 0.0
            continue
        if not started or line[:2] not in ("G1", "G0"):
            continue
        d = dict((m[0], float(m[1]))
                 for m in re.findall(r"([XYF])(-?[\d.]+)", line))
        if "F" in d:
            f = d["F"]
        nx, ny = d.get("X", x), d.get("Y", y)
        if None not in (x, y, nx, ny) and f:
            dist = ((nx - x) ** 2 + (ny - y) ** 2) ** 0.5
            if dist:
                t += dist / f * 60
        if nx is not None:
            x = nx
        if ny is not None:
            y = ny
    if started:
        out.append(t * 1.07)
    return out


LAYER_S = layer_times(a.gcode) if a.gcode else []


# Measured 2026-09-07 on a frame print whose every layer is geometrically
# identical, three interleaved standard control blocks agreeing to 1.3 %.
# Mode 4 is NOT faster than standard while mode 3 is 30 % faster than both. It
# is accepted and echoed back, and the touchscreen offers no way to pick it -
# an unimplemented protocol value rather than a mislabelled mode, so its factor
# is 1.0 by measurement and not by fallback. Without this, a print switched to quiet takes twice
# as long as its own gcode says and the budget below fires on a healthy job:
# that is exactly what happened on 2026-09-06, layer 25.
SPEED_FACTOR = {1: 0.513, 2: 1.000, 3: 1.300, 4: 1.006}


def stall_budget(layer, mode=2):
    """Seconds the given layer may take before it counts as hung."""
    if not LAYER_S:
        return STALL_MAX
    i = min(max(layer, 1), len(LAYER_S)) - 1
    # An unknown mode falls back to 1.0 rather than guessing: too generous is
    # a late alert, too tight is a false one, and the false one is what makes
    # an operator stop reading the mails.
    return (LAYER_S[i] / SPEED_FACTOR.get(mode, 1.0)) * STALL_FACTOR + STALL_MARGIN
slug = re.sub(r"[^A-Za-z0-9_-]+", "-", a.label).strip("-").lower()
_LOGDIR = (os.environ.get("KOBRA_LOG_DIR")
           or ("/var/log/kobra" if os.path.isdir("/var/log/kobra")
               else os.path.expanduser("~/.config/kobra")))
EVENTS = os.path.join(_LOGDIR, "events.jsonl")
MAILER = os.path.expanduser(os.environ.get("KOBRA_MAILER", "~/bin/send-mail.py"))
LOG = os.path.join(_LOGDIR, "watch-%s.log" % slug)


def log(msg):
    """Append to the log, but never die of it.

    log() is called from the alert paths and from the crash handler itself, so
    an unwritable log - a full disk, a missing directory - must not be what
    takes the watchdog down or swallows the crash mail. Failures fall back to
    stderr rather than passing silently.
    """
    line = time.strftime("%H:%M:%S ") + msg
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except OSError as e:
        print("kobra-watch: cannot write %s (%s): %s" % (LOG, e, line),
              file=sys.stderr)


def run(cmd, timeout=90):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception as e:
        return "ERROR %s" % e


def status():
    return run(["kobra", "status"], 60)


def speed_mode(txt):
    """The printer's speed mode from a `kobra status` block; 2 when absent.

    kobra status prints the line only when the mode is NOT standard, so its
    absence is the normal case and means 2. Reading it matters because the
    mode multiplies every feedrate in the gcode, and the budgets below are
    computed from the gcode.
    """
    m = re.search(r"speed:\s*\S+\s*\((\d+)\)", txt)
    return int(m.group(1)) if m else 2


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


def snapshots(tag, n, gap=8):
    """n Aufnahmen in eine Mail, nicht in n Mails.

    Dieselbe Idee wie snapshot(), nur mehrfach: fuer das fertige Teil. Ein
    einziges Bild ist die Vorgabe, seit der Drucker am Ende stillsteht und
    der Kopf nichts mehr verdeckt; mehr als eines ist nur noetig, wenn man
    das Teil aus mehreren Richtungen sehen will. Der Abstand ist kurz - es
    geht nicht darum, eine Bewegung zu zeigen, sondern Standpunkte.
    """
    pfade = []
    for i in range(max(1, n)):
        if i:
            time.sleep(gap)
        p = snapshot("%s-%d" % (tag, i + 1))
        if p:
            pfade.append(p)
    return pfade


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


def mail_shots(*extra, anzahl=None):
    """Eine Aufnahmeserie anstossen, ohne auf sie zu warten.

    Ausgelagert nach kobra-mail-shots, damit dieselbe Serie auch von Hand und
    aus anderen Skripten kommt. Abgekoppelt gestartet: die Serie laeuft
    Minuten, und solange darf die Fehlererkennung hier nicht stillstehen.

    anzahl uebergeht --shots. Das braucht der Abschluss: das Ergebnis ist das
    einzige, was aus dem Log nicht hervorgeht, und es soll auch dann kommen,
    wenn waehrend des Drucks bewusst keine Bilder gewuenscht waren.
    """
    n = a.shots if anzahl is None else anzahl
    if not n:
        return
    cmd = [os.path.expanduser("~/bin/kobra-mail-shots"),
           "--shots", str(n), "--label", a.label] + [str(x) for x in extra]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        log("mail-shots angestossen (%s)" % " ".join(str(x) for x in extra[:2]))
    except OSError as e:
        log("mail-shots fehlgeschlagen: %s" % e)


def alert(subject, body):
    """Eine Meldung, eine Mail - Text und ein Bild.

    Hier stand bis 2026-09-14 zusaetzlich ein mail_shots-Aufruf, der Minuten
    spaeter eine zweite Mail mit einer Bilderserie nachschob. Der Kopf steht
    bei einer Stoerung still, das zweite Bild war also fast dasselbe wie das
    erste, und was danach passiert, steht ohnehin im Log. Zwei Mails pro
    Ereignis sind Rauschen; die eine traegt alles, was man zum Handeln braucht.
    """
    shot = snapshot("alert")
    body += "\n\n-- letzte Statusausgabe --\n" + status()
    body += "\n-- letzter Fehler laut kobra last-error --\n" + run(["kobra", "last-error"], 60)
    send_mail(subject, body, [shot])


def _crash(exc_type, exc, tb):
    """Mail if the watchdog dies of anything other than a normal exit.

    Without this the failure mode is silent: the process is simply gone, the
    log stops mid-print, and the operator has no way to tell "nothing went
    wrong" from "nobody is watching". SystemExit never reaches an excepthook,
    so the ordinary exits below are unaffected; Ctrl-C is excluded because an
    interactive stop is not news.
    """
    import traceback
    if issubclass(exc_type, KeyboardInterrupt):
        return sys.__excepthook__(exc_type, exc, tb)
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    log("CRASHED:\n" + text)
    send_mail("Kobra: %s - Watchdog abgestuerzt, niemand ueberwacht mehr" % a.label,
              "Der Watchdog ist mit einem Fehler ausgestiegen.\n\nDer Druck "
              "laeuft moeglicherweise weiter, wird aber NICHT mehr "
              "ueberwacht.\n\n" + text)
    sys.__excepthook__(exc_type, exc, tb)
    # Returning from an excepthook does NOT set the exit status - CPython still
    # exits 1, which is the code for "finished, but alerted". A crashed
    # watchdog would be indistinguishable from a print that merely had a
    # hiccup, so force the documented 2. Verified 2026-09-05; os._exit skips
    # cleanup, which is fine because the mail and the log are already written.
    sys.stderr.flush()
    os._exit(2)


sys.excepthook = _crash

NOISE = ("device on", "device off")
# 用户发起 = "user initiated": the operator's own pause/stop from panel or CLI.
# 10401 pause, 10601 stop - not faults, and mailing about them is a false alarm.
USER_CODES = (10401, 10601)

# Truncated to the second because kobra-logger writes whole-second stamps
# ("%Y-%m-%dT%H:%M:%S%z"). With microseconds kept, a fault logged later in the
# watchdog's own start second compares as older than T0 and is dropped.
T0 = datetime.datetime.now().astimezone().replace(microsecond=0)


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
                if ts is None or ts < T0:
                    continue
                if (d.get("code") in USER_CODES) != user:
                    continue
                if not user and any(n in (d.get("msg") or "") for n in NOISE):
                    continue
                out.append((ts, d))
    except FileNotFoundError:
        pass                      # normal before kobra-logger's first write
    except OSError as e:
        # Any other read failure means the fault channel is gone. Dying here
        # would leave the print unwatched; carrying on quietly would be worse
        # still, because faults would then pass unnoticed and the log would
        # look healthy. So say it once, out loud, and keep watching the
        # signals that do not depend on this file - the layer counter and an
        # early return to free.
        global alerted
        if once("events-unreadable"):
            log("cannot read %s (%s) - fault detection is blind" % (EVENTS, e))
            alerted = True
            send_mail("Kobra: %s - Fehlerprotokoll unlesbar" % a.label,
                      "Der Watchdog kann %s nicht lesen:\n  %s\n\n"
                      "Meldungen des Druckers werden dadurch NICHT erkannt. "
                      "Schichtzaehler und vorzeitiges Ende werden weiter "
                      "ueberwacht.\n\nLaeuft kobra-logger noch? "
                      "systemctl --user status kobra-logger"
                      % (EVENTS, e))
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


# A second mail for the pause that a just-reported fault already explains is
# noise: the printer pauses itself a few seconds after the fault it reported.
FAULT_PAUSE_S = 120
# Faults are batched rather than mailed one per poll. A printer stuck in a
# fault loop would otherwise mail every 30 s, and the one thing worse than an
# alert nobody reads is a hundred of them.
FAULT_COOLDOWN_S = 300

t0 = time.time()
printing_since = None
last_layer, last_layer_at, last_total = 0, t0, 0
paused_handled = pause_flagged = False
alerted = False
# Identity, not a timestamp watermark. Stamps are whole seconds, so two
# distinct faults can share one; a ">= last seen" cut would then drop the
# second one permanently if a poll happened to read between the two writes.
seen_faults = set()
fault_queue = []
last_fault_mail = 0.0
fired = set()
letzte_periodische = time.time()


def mail_faults():
    """Send everything queued, if anything is. Also called before exiting.

    The cooldown holds faults back so a printer stuck in a fault loop cannot
    mail every poll. Without a flush on the way out, a fault queued in the last
    five minutes of a print would be named in no mail at all, while the closing
    mail told the operator to consult mails that never mentioned it.
    """
    global alerted, last_fault_mail, fault_queue
    if not fault_queue:
        return
    alert("Kobra: Fehler beim %s-Druck (Schicht %d/%d)"
          % (a.label, last_layer, last_total),
          "Der Drucker hat einen Fehler gemeldet:\n\n" +
          "\n".join(json.dumps(d, ensure_ascii=False) for _, d in fault_queue) +
          "\n\nDer Watchdog laeuft weiter und meldet sich wieder, wenn der "
          "Druck endet oder etwas Neues passiert.")
    fault_queue = []
    last_fault_mail = time.time()
    alerted = True


def once(key):
    """True the first time a deadline fires, so it alerts once, not per poll.

    The conditions below stay true once they trip - a stalled layer counter
    keeps being stalled - so without a latch each would mail every poll. The
    stall latch is cleared again when the counter moves, so a print that
    stalls, recovers and stalls again is reported both times.
    """
    if key in fired:
        return False
    fired.add(key)
    return True
log("watchdog started label=%s job=%s init=%.0fm l1=%s stall=%s "
    "shots=%d done-shots=%d"
    % (a.label, a.job or "?", a.init_max,
       ("%.0fm from gcode" % (stall_budget(1) / 60) if LAYER_S
        else "%.0fm" % a.l1_max),
       ("per-layer from gcode" if LAYER_S else "%.0fm" % a.stall_max),
       a.shots, a.done_shots))
log("  Aufnahmen: %d bei Schicht 2, %d am Ende, %s periodisch"
    % (a.start_shots, a.done_shots,
       ("%d alle %.0f min" % (a.shots, a.shot_every)) if a.shots else "keine"))
if LAYER_S:
    log("  %d Schichten aus dem gcode: langsamste %.0f min, Median %.1f min, "
        "Summe %.1f h - Budget je Schicht = %.1fx + %.0f min"
        % (len(LAYER_S), max(LAYER_S) / 60,
           sorted(LAYER_S)[len(LAYER_S) // 2] / 60, sum(LAYER_S) / 3600,
           STALL_FACTOR, STALL_MARGIN / 60))
elif a.gcode:
    log("  WARNUNG: %s nicht lesbar - zurueck auf pauschal %.0f min"
        % (a.gcode, a.stall_max))

while True:
    status_txt = status()
    printer, state, layer, total = parse(status_txt)
    mode = speed_mode(status_txt)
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
        fired.discard("stall")
        if printing_since is None:
            printing_since = now
            log("layer 1 started after %.1f min" % ((now - t0) / 60))
        # Erst bei Schicht 2: dann liegt die erste fertig da und laesst sich
        # als Ganzes beurteilen. Waehrend Schicht 1 zeigt das Bild eine halb
        # gedruckte Schicht und beantwortet die Haftungsfrage nicht.
        if last_layer >= 2 and once("start-shots"):
            mail_shots("--note", "Aufnahmen zu Beginn von Schicht 2: die "
                                 "erste Schicht liegt fertig da und laesst "
                                 "sich auf Haftung und Linienverbund "
                                 "beurteilen. Einzelne Bilder sind "
                                 "ueberbelichtet, weil der Druckkopf vor der "
                                 "Linse steht - deshalb mehrere.",
                       anzahl=a.start_shots)

    # Only faults not reported yet. fault_events() returns
    # everything since startup on every call, so without the watermark the
    # first fault would be re-mailed for the rest of the print.
    fresh = []
    for ts, d in fault_events(user=False):
        key = (d.get("ts"), d.get("code"), d.get("msg"))
        if key not in seen_faults:
            seen_faults.add(key)
            fresh.append((ts, d))
    if fresh:
        fault_queue.extend(fresh)
        log("fault: " + "; ".join(str(d.get("code")) + " " + str(d.get("msg"))
                                  for _, d in fresh))
    if fault_queue and now - last_fault_mail >= FAULT_COOLDOWN_S:
        mail_faults()

    if state == "paused":
        # Decide once on entry and latch. A long operator pause stops
        # re-broadcasting its reason, so re-deciding every poll would start
        # alerting partway through one.
        if not paused_handled:
            paused_handled = True
            if operator_acted_within(now_dt, 3 * a.poll + 60):
                log("paused by the operator at layer %d/%d - watching on, no mail"
                    % (last_layer, last_total))
            elif now - last_fault_mail <= FAULT_PAUSE_S:
                # The fault mail went out seconds ago and named the cause.
                log("paused right after the reported fault - no second mail")
                pause_flagged = True
            else:
                alert("Kobra: %s-Druck pausiert (Schicht %d/%d)"
                      % (a.label, last_layer, last_total),
                      "Der Drucker hat sich selbst pausiert.")
                alerted = True
                pause_flagged = True
        # Keep watching across the pause instead of exiting, or everything after
        # the resume runs unmonitored. Hold the stall timer too - the layer
        # counter cannot advance while the head is parked.
        last_layer_at = now
        time.sleep(a.poll)
        continue
    # Only a state that positively says "running" counts as a resume. `state`
    # is None whenever `kobra status` times out or omits the job block, and
    # reading that as "no longer paused" mailed a false all-clear and then
    # re-decided the pause on the next good poll - two wrong mails from one
    # dropped status query, and exactly the re-decision the latch prevents.
    if paused_handled and state not in (None, "paused"):
        paused_handled = False
        log("running again at layer %d/%d" % (last_layer, last_total))
        if pause_flagged:
            # Close the loop for whoever read the alert. Resuming is usually a
            # person at the panel, and they cannot see that the watchdog noticed.
            pause_flagged = False
            send_mail("Kobra: %s laeuft wieder (Schicht %d/%d)"
                      % (a.label, last_layer, last_total),
                      "Der Druck wurde fortgesetzt und laeuft weiter.\n\n"
                      "Der Watchdog ueberwacht ihn bis zum Ende.\n\n" + status())

    # last_total gates this: without it, starting the watchdog before the print
    # (slicing plus upload easily exceeds the grace period) mails "ended early"
    # for a job that has not begun. A printer that never starts at all is caught
    # by the init deadline below instead.
    if printer == "free" and last_total and now - t0 > 120:
        mail_faults()
        if operator_acted_within(now_dt, 3 * a.poll + 60):
            log("stopped by the operator at layer %d/%d - no mail"
                % (last_layer, last_total))
            sys.exit(1 if alerted else 0)
        if last_layer >= last_total - 1:
            log("print finished after %.1f min (layer %d/%d)%s"
                % ((now - t0) / 60, last_layer, last_total,
                   " - with alerts along the way" if alerted else ""))
            # Sent for a clean run too, since 2026-09-07. Silence on
            # success was meant to avoid noise, but one mail per print is not
            # noise - and "no mail" was ambiguous in the worst way: it looked
            # identical to a watchdog that had quietly died, which is the one
            # failure this tool exists to prevent.
            # Eine Mail mit allem: Abschluss, Statuszeilen und dem Bild der
            # fertigen Platte. Bis 2026-09-14 kam das Bild in einer eigenen,
            # Minuten spaeteren Mail - zwei Mails fuer ein Ereignis, und die
            # zweite sagte nichts, was die erste nicht schon gesagt haette.
            if not a.no_done_mail:
                send_mail("Kobra: %s fertig (Schicht %d/%d)"
                          % (a.label, last_layer, last_total),
                          ("Der Druck ist durchgelaufen. Unterwegs gab es "
                           "Meldungen - siehe die frueheren Mails und %s.\n\n"
                           % LOG if alerted else
                           "Der Druck ist ohne Zwischenfall durchgelaufen "
                           "(%.1f min).\n\n" % ((now - t0) / 60)) + status(),
                          snapshots("fertig", a.done_shots))
            sys.exit(1 if alerted else 0)
        alert("Kobra: %s-Druck vorzeitig beendet (Schicht %d/%d)"
              % (a.label, last_layer, last_total),
              "Der Drucker ist wieder frei, obwohl der Druck noch nicht fertig war.")
        # Das Ausweich-mail_shots, das hier bis 2026-09-14 stand, ist mit der
        # Konsolidierung von alert() entfallen: die Meldung bringt ihr Bild
        # jetzt selbst mit, auch von der abgebrochenen Platte.
        sys.exit(1)

    if printing_since is None and now - t0 > INIT_MAX and once("init"):
        alerted = True
        alert("Kobra: %s - Initialisierung dauert zu lange" % a.label,
              "Nach %.0f Minuten laeuft immer noch kein Druck (Bed-Mesh/Aufheizen haengt?).\n"
              "printer=%s state=%s layer=%d" % (a.init_max, printer, state, last_layer))
        # Unlike the other alerts this one exits, and must. The free-printer
        # branch above is gated on last_total, which is only ever set from a
        # parsed layer count - so if the print never started there is nothing
        # to watch and nothing that will ever end the loop. Staying alive here
        # leaks one watchdog per aborted start.
        mail_faults()
        sys.exit(1)

    # Schicht 1 bekommt dasselbe Budget aus dem Gcode wie jede andere. Eine
    # pauschale Minutenzahl kann das nicht: auf dem Flugkreisel-Getriebesatz
    # sagte die Datei 22 min fuer die erste Schicht voraus, und ein --l1-max 15
    # meldete daraufhin einen gesunden Druck als haengend (2026-09-11). Ohne
    # --gcode bleibt es beim Flaggenwert.
    l1_frist = stall_budget(1, mode) if LAYER_S else L1_MAX
    if (printing_since is not None and last_layer < 2
            and now - printing_since > l1_frist and once("l1")):
        alerted = True
        alert("Kobra: %s - erste Schicht dauert zu lange" % a.label,
              "Die erste Schicht laeuft seit %.0f Minuten, erlaubt waren %.0f "
              "(%s)." % ((now - printing_since) / 60, l1_frist / 60,
                         "aus dem Gcode" if LAYER_S else "--l1-max"))

    budget = stall_budget(last_layer, mode)
    if last_layer >= 2 and now - last_layer_at > budget and once("stall"):
        alerted = True
        alert("Kobra: %s - Schichtzaehler steht (Schicht %d/%d)"
              % (a.label, last_layer, last_total),
              "Seit %.0f Minuten keine neue Schicht - erwartet waren fuer "
              "diese Schicht %.0f Minuten (Geschwindigkeitsmodus %d, Faktor "
              "%.3f), das Budget lag bei %.0f. Der Druck haengt vermutlich."
              % ((now - last_layer_at) / 60,
                 (LAYER_S[min(last_layer, len(LAYER_S)) - 1] / 60
                  / SPEED_FACTOR.get(mode, 1.0) if LAYER_S else 0),
                 mode, SPEED_FACTOR.get(mode, 1.0),
                 budget / 60))

    # Lebenszeichen. Ganz am Ende der Schleife, damit eine haengende Kamera
    # die Fehlererkennung oben nicht verzoegert - kobra-mail-shots laeuft
    # abgekoppelt weiter, waehrend hier weiter gepollt wird.
    if a.shots and now - letzte_periodische > a.shot_every * 60:
        letzte_periodische = now
        mail_shots("--note", "Lebenszeichen alle %.0f Minuten, Schicht %d/%d."
                             % (a.shot_every, last_layer, last_total))

    time.sleep(a.poll)
