#!/bin/bash
# Detect CSI cameras on the host and write output for the container to read.
# Run this before docker compose up, or from a systemd unit.
OUT="/home/mobeye/Documents/rpistream/.csi-cameras.txt"
if command -v rpicam-vid &>/dev/null; then
    rpicam-vid --list-cameras 2>/dev/null > "$OUT"
else
    echo "No rpicam-vid available" > "$OUT"
fi
