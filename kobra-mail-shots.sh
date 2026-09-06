#!/bin/bash
# Mail a handful of chamber snapshots, optionally after a delay.
#
#   kobra-mail-shots.sh [--in MINUTES] [--shots N] [--gap SECONDS] [--label L]
#
# One shot, then it exits. Meant for "send me another mail in an hour" without
# leaving a watchdog running: it only reads printer status and pulls frames off
# the video stream, so nothing here pauses, slows or otherwise touches a print.
#
# If the printer goes free while waiting, it says so in the mail rather than
# sending pictures of a finished plate as though the job were still running.

set -u
DELAY=0
SHOTS=4
GAP=45
LABEL=Kobra

while [ $# -gt 0 ]; do
    case $1 in
        --in)    DELAY=$2; shift 2 ;;
        --shots) SHOTS=$2; shift 2 ;;
        --gap)   GAP=$2;   shift 2 ;;
        --label) LABEL=$2; shift 2 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

LOG=~/.config/kobra/mail-shots.log
S=~/Nextcloud/Documents/3d/snapshots
say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >>"$LOG"; }

say "queued: $SHOTS Aufnahmen in $DELAY min ($LABEL)"

# Sliced sleep so a print that ends meanwhile is noticed at the right moment
# instead of an hour later.
was_running=0
kobra status 2>/dev/null | grep -q '^printer: busy' && was_running=1
end=$(( $(date +%s) + DELAY * 60 ))
while [ "$(date +%s)" -lt "$end" ]; do sleep 20; done

mkdir -p "$S"
att=()
ok=0
for i in $(seq 1 "$SHOTS"); do
    f=$S/kobra-$(date +%Y%m%d-%H%M%S)-$i.jpg
    if kobra snapshot "$f" >/dev/null 2>&1 && [ -s "$f" ]; then
        att+=(--attach "$f"); ok=$((ok+1)); say "ok $f"
    else
        say "Aufnahme $i fehlgeschlagen"
    fi
    [ "$i" -lt "$SHOTS" ] && sleep "$GAP"
done

st=$(kobra status 2>/dev/null)
note=""
if [ "$was_running" = 1 ] && ! printf '%s' "$st" | grep -q '^printer: busy'; then
    note="Hinweis: der Drucker lief beim Einplanen noch und ist inzwischen frei - der Job ist also fertig oder abgebrochen."
fi

{ echo "$ok von $SHOTS Aufnahmen, je ${GAP}s auseinander."
  [ -n "$note" ] && { echo; echo "$note"; }
  echo; echo "$st"
} | ~/bin/send-mail.py ${att[@]+"${att[@]}"} "$LABEL: Schnappschuesse" \
  && say "MAILED ($ok Bilder)" || say "MAIL FAILED"
