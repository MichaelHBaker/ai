#!/usr/bin/env bash
# Install / update the robot-voice service so the voice program starts at boot.
#   cd ~/ai && bash service/install.sh
# Safe to run again after a `git pull` that changed the service file.
set -eu
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
sudo cp "$REPO/service/robot-voice.service" /etc/systemd/system/robot-voice.service
sudo systemctl daemon-reload
sudo systemctl enable robot-voice
sudo systemctl restart robot-voice
sleep 2
systemctl --no-pager status robot-voice | head -12
echo
echo "Follow it with:  journalctl -u robot-voice -f     (Ctrl-C there only stops watching)"
