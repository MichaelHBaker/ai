#!/usr/bin/env bash
# Install / update the robot-voice service so the voice program starts at boot.
#   cd ~/ai && bash service/install.sh
# Safe to run again after a `git pull` that changed the service file.
set -eu
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The voice program's "shut down" runs `sudo -n systemctl poweroff` as michael, and a
# service cannot type a sudo password (Dec 11 2026: "sudo: a password is required", the
# Pi stayed up). Allow exactly that one command without a password - nothing else.
RULE=/etc/sudoers.d/robot-poweroff
echo "michael ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff" | sudo tee "$RULE.tmp" >/dev/null
sudo chmod 440 "$RULE.tmp"
sudo visudo -cf "$RULE.tmp" && sudo mv "$RULE.tmp" "$RULE"
# Owner, Dec 12 2026: let Claude deploy over ssh - restart / start / stop of THIS service
# only (exact command lines; sudoers matches them literally).
RULE=/etc/sudoers.d/robot-voice-restart
printf '%s\n' \
  "michael ALL=(root) NOPASSWD: /usr/bin/systemctl restart robot-voice" \
  "michael ALL=(root) NOPASSWD: /usr/bin/systemctl start robot-voice" \
  "michael ALL=(root) NOPASSWD: /usr/bin/systemctl stop robot-voice" \
  | sudo tee "$RULE.tmp" >/dev/null
sudo chmod 440 "$RULE.tmp"
sudo visudo -cf "$RULE.tmp" && sudo mv "$RULE.tmp" "$RULE"

sudo cp "$REPO/service/robot-voice.service" /etc/systemd/system/robot-voice.service
sudo systemctl daemon-reload
sudo systemctl enable robot-voice
sudo systemctl restart robot-voice
sleep 2
systemctl --no-pager status robot-voice | head -12
echo
echo "Follow it with:  journalctl -u robot-voice -f     (Ctrl-C there only stops watching)"
