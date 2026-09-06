#!/bin/bash
# Drop the print speed for a range of layers of the RUNNING print, then put it
# back. For a job whose gcode was sliced without the slowdown it needed: the
# speed mode is the only lever left once the file is on the printer.
#
#   kobra-speed-window.sh <from-layer> <until-layer> [slow-mode] [fast-mode]
#
# Switches to <slow-mode> when the layer counter reaches <from-layer> and back
# to <fast-mode> when it reaches <until-layer>. Restores <fast-mode> and exits
# if the printer goes free (finished, cancelled or faulted) - leaving a print
# crawling because the watcher died is worse than not slowing it at all.

set -u
FROM=${1:?from-layer}
UNTIL=${2:?until-layer}
SLOW=${3:-quiet}
FAST=${4:-standard}
LOG=~/.config/kobra/speed-window.log

say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >>"$LOG"; }

layer() { kobra status 2>/dev/null | sed -n 's/.*layer \([0-9]\+\)\/.*/\1/p' | head -1; }
free_p() { kobra status 2>/dev/null | grep -q '^printer: free'; }

say "watcher started: $SLOW from layer $FROM, $FAST from layer $UNTIL"

restore() { kobra speed "$FAST" >/dev/null 2>&1 && say "restored $FAST"; }

# phase 1: wait for the slow window to open
while :; do
    if free_p; then say "printer free before layer $FROM - nothing to do"; exit 0; fi
    l=$(layer)
    [ -n "$l" ] && [ "$l" -ge "$FROM" ] && break
    sleep 20
done
kobra speed "$SLOW" >/dev/null 2>&1 && say "layer $(layer): set $SLOW"

# phase 2: wait for it to close
while :; do
    if free_p; then say "printer free during the window"; restore; exit 0; fi
    l=$(layer)
    [ -n "$l" ] && [ "$l" -ge "$UNTIL" ] && break
    sleep 20
done
say "layer $(layer): window over"
restore
