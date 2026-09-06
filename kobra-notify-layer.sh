#!/bin/bash
# Mail a snapshot once a given layer has been running for a while.
#
#   kobra-notify-layer.sh <layer> <minutes> [label]
#
# Waits for the layer counter to reach <layer>, lets it run <minutes>, then
# grabs a chamber frame and mails it. One shot, then it exits.
#
# It only ever reads printer status and pulls the video stream - nothing here
# pauses, slows or otherwise touches the print.

set -u
LAYER=${1:?layer}
MINUTES=${2:?minutes}
LABEL=${3:-Kobra}
LOG=~/.config/kobra/notify-layer.log
SHOTS=~/Nextcloud/Documents/3d/snapshots

say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >>"$LOG"; }

status()  { kobra status 2>/dev/null; }
cur()     { status | sed -n 's/.*layer \([0-9]\+\)\/.*/\1/p' | head -1; }
free_p()  { status | grep -q '^printer: free'; }

say "waiting for layer $LAYER + $MINUTES min ($LABEL)"

while :; do
    if free_p; then say "printer free before layer $LAYER - nothing to report"; exit 0; fi
    l=$(cur)
    [ -n "$l" ] && [ "$l" -ge "$LAYER" ] && break
    sleep 20
done
say "layer $LAYER reached, waiting $MINUTES min"

# Sleep in slices so a print that dies meanwhile is noticed instead of being
# mailed about as if it were running.
end=$(( $(date +%s) + MINUTES * 60 ))
while [ "$(date +%s)" -lt "$end" ]; do
    if free_p; then say "printer went free while waiting - no mail"; exit 0; fi
    sleep 20
done

mkdir -p "$SHOTS"
shot=$SHOTS/kobra-$(date +%Y%m%d-%H%M%S)-layer$LAYER.jpg
if kobra snapshot "$shot" >/dev/null 2>&1 && [ -s "$shot" ]; then
    say "snapshot $shot"
    att=(--attach "$shot")
else
    say "snapshot failed - mailing without it"
    att=()
fi

st=$(status)
printf '%s hat Schicht %s seit %s Minuten am Laufen.\n\n%s\n' \
       "$LABEL" "$LAYER" "$MINUTES" "$st" |
    ~/bin/send-mail.py ${att[@]+"${att[@]}"} \
        "$LABEL: Schicht $LAYER laeuft seit $MINUTES min" \
    && say "MAILED" || say "MAIL FAILED"
