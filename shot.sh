#!/bin/sh
# Screenshot: äußerer tmux rendert den inneren (bov) -> Text (.txt) und Farbbild (.png).
# Aufruf: shot.sh <verbund-fenster> <name-ohne-endung>
tmux -L "${BOV_SOCK:-bov}" select-window -t "${BOV_SOCK:-bov}:=$1"
tmux -L shot kill-server 2>/dev/null
tmux -L shot new-session -d -x ${SHOT_W:-120} -y ${SHOT_H:-30} "tmux -L ${BOV_SOCK:-bov} attach -t ${BOV_SOCK:-bov}"
sleep 1
tmux -L shot capture-pane -p > "$2.txt"
tmux -L shot capture-pane -p -e > "$2.ansi"
tmux -L shot kill-server
python3 "$(dirname "$0")/tools/ansi2png.py" "$2.ansi" "$2.png" && rm "$2.ansi"
