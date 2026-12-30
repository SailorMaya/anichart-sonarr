#!/bin/bash
# Unraid "User Scripts" plugin: add a new script, paste this in, and schedule it
# (for example "Scheduled Daily"). Put anichart-sonarr.py and your
# anichart-sonarr.conf on the flash drive or in appdata first.
# Unraid's python3 has no working ssl module; the script uses curl for HTTPS then.
DIR=/mnt/user/appdata/anichart-sonarr
python3 "$DIR/anichart-sonarr.py" --config "$DIR/anichart-sonarr.conf"
