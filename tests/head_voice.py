#!/usr/bin/env python3
"""The robot's voice program: greets people, answers "see me", powers off on request.

- greeter.KIDS (default, Dec 11 2026): starts with "hi! I am Robbie. we can play if you
  say, let's play". "let's play" (or "play with me") -> a game of catch (come_home.py
  chase). "stop playing" / "done playing" / stop words end it, any voice.

- Greets on its own (greeter.py): an unknown face is asked to come closer and turn its
  head, learned, asked its name; a known face gets "hello NAME".
- "see me" -> "yes, 24 inches" / "yes, NAME, 4 feet" / "no" + why.

Touches no motor GPIO, does not use the Hailo. Run through the wrapper:

    bash tests/run.sh tests/head_voice.py [MAX_IN]       (default 300 in = 25 ft)

Stream with the face boxes still at http://robot.local:8000/. Ctrl-C to quit.
Every "see me" also saves a snapshot: both cameras side by side (LEFT | RIGHT, boxes drawn)
with the answer and the reason printed on it, to ~/captures/seeme_<time>.jpg on the Pi
(mode 700, never in git: it shows people's faces). Delete with: rm -r ~/captures
Uses head_gate.py (YuNet faces in both cameras + stereo range) and the mic/speaker/Vosk
setup from voice_bottle.py (devices found by name). Replies never contain a command
phrase, so the mic hearing the speaker cannot re-trigger anything.

"shut down" twice within SHUTDOWN_WINDOW_S powers the Pi off (sudo systemctl poweroff);
wait for the Pi's LED to turn red (Pi 5: red = shut down), then turn the rocker off. One "shut down" alone only
asks "say it again to power off" - so a stray one (or a child) cannot cut power.

Runs at boot as the systemd service robot-voice (service/robot-voice.service, installed by
service/install.sh). While the service runs it owns the cameras and mic: stop it first for
any other test:  sudo systemctl stop robot-voice   (logs: journalctl -u robot-voice -f)
"""
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time

import cv2
import numpy as np
from vosk import KaldiRecognizer, Model, SetLogLevel, SpkModel

import cam_detect
import greeter
import head_gate
import voice_bottle as vb

QUESTION = "see me"
STOP_WORDS = ("stop", "halt", "freeze")
PLAY = ("let's play", "play with me")   # kids mode: start the catch game (Dec 12 2026;
                            # "let's" checked in the Vosk vocabulary on the Pi)
END_PLAY = ("stop playing", "done playing", "all done", "i am done", "finished")
NEW_HOME = "start here"     # after carrying the robot: here is home now. Deliberately no
                            # "home" in it - a half-heard "new home" would DRIVE.
PATH_FILE = os.path.expanduser("~/.robot_path.json")
SPK_MODEL_DIR = os.path.expanduser("~/models/vosk-model-spk-0.4")   # voice prints
COME, GO_HOME = greeter.COME, greeter.GO_HOME
PLAYER_ONLY = (COME, GO_HOME, "done")   # in play mode: player's voice only. NOT "start
# here" (a grown-up carries the robot - owner, Dec 11 2026: kids must not pick it up) and
# NOT the stop words: both work in any voice.


def forget_path():
    try:
        os.remove(PATH_FILE)
    except OSError:
        pass
MOVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "come_home.py")


class Mover:
    """Runs come_home.py as a child (it owns the motors) and feeds it the player's legs.
    After it exits the PWM pins are pulled down (gpiozero leaves them floating)."""

    def __init__(self, greet):
        self.greet, self.proc, self.kind = greet, None, None
        self.result = None
        self.events = []         # chase: "caught" / "tired", spoken by the main loop

    def busy(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, kind):
        self.kind, self.result = kind, None
        self.proc = subprocess.Popen([sys.executable, "-u", MOVE, kind], text=True,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        # home uses it too: backing away, it steers to keep the player where they were
        threading.Thread(target=self._feed, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        for line in proc.stdout:
            line = line.rstrip()
            print(f"[move] {line}", flush=True)
            if line.startswith("RESULT "):
                self.result = line[7:]
            elif line.startswith("EVENT "):
                self.events.append(line[6:])

    def _feed(self, proc):
        while proc.poll() is None:
            seen = self.greet.player_seen()
            pp = head_gate.people           # + when the picture was taken (chase: fresh only)
            msg = (f"P {seen[1]:.1f} {head_gate.feet_in(pp['box']):.1f} {pp['t']:.3f}"
                   if seen else "N")
            obs = " ".join(                 # O <dist_in> <left_deg> <right_deg> ...
                f"{head_gate.feet_in(b):.0f} {greeter.bearing_of(b[0]):.1f} "
                f"{greeter.bearing_of(b[2]):.1f}" for b in
                [b for _, b in pp["obstacles"]]
                + (pp["floor"] if time.time() - pp["floor_t"] < 0.6 else []))
            msg += f"\nO {pp['t']:.3f} {obs}" if seen else ""
            try:
                proc.stdin.write(msg + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, ValueError):
                return
            time.sleep(0.1)

    def stop(self):
        if self.busy():
            self.proc.send_signal(signal.SIGINT)

    def finished(self):
        """Once, after the child has exited: pull PWM down and return (kind, result)."""
        if self.proc is None or self.proc.poll() is None:
            return None
        self.proc.wait()
        vb.pull_down()
        self.proc = None
        return self.kind, self.result or "stopped"


def move_reply(kind, result, name):
    if kind == "chase":
        return None if result == "stopped" else "oops, I have to stop"
    if kind == "come":
        if result.startswith("arrived"):
            return f"here I am, {name}"
        if result == "lost":
            return f"I lost you, {name}"
        return None if result == "stopped" else "I had to stop"
    if result == "home":
        return "I am home"
    if result == "no_path":
        return "I am already home"
    return None if result == "stopped" else "I could not get all the way home"
STALE_S = 1.5        # a detection result older than this counts as "not looking"
CAPTURES = os.path.expanduser("~/captures")
SHUTDOWN = "shut down"
SHUTDOWN_WINDOW_S = 10


def answer(greet=None):
    s = head_gate.state
    if time.time() - s["t"] > STALE_S:
        return "sorry, my cameras are not running"
    if s["head"] is not None:
        z = s["head"]
        who = f"{s['name']}, " if s.get("name") else ""
        return f"yes, {who}{z:.0f} inches" if z < 60 else f"yes, {who}{z / 12:.0f} feet"
    seen = greet.player_seen() if greet else None      # play mode: legs are enough
    if seen:
        name, deg = seen
        where = ("straight ahead" if abs(deg) < 8
                 else f"on my {'right' if deg > 0 else 'left'}")
        box = head_gate.people["box"]
        feet = head_gate.feet_in(box)
        print(f"  legs: bearing {deg:+.1f} deg, feet row {box[3]}, feet {feet:.0f} in "
              f"(FEET_K {head_gate.FEET_K:.0f}, FEET_V0 {head_gate.FEET_V0:.0f})", flush=True)
        far = (f", about {feet:.0f} inches" if feet < 60
               else f", about {feet / 12:.0f} feet" if feet < 999 else "")
        return f"yes, {name}, I see your legs, {where}{far}"
    if greet and greet.mode == "play":
        return f"no, {greet.player}, I cannot see you"
    reason = s["reason"]
    m = re.search(r"too far (\d+)in", reason)
    if m:
        return f"no, you are {m.group(1)} inches away. come closer"
    if "too far" in reason:
        return "no, I only see faces far away"
    if "biggest" in reason:       # a face in each camera, but they did not pair up
        return "no, my two cameras do not agree on your face"
    if "only still faces" in reason:
        return "no, I only see pictures. wave or move a little"
    if "no face matched" in reason:
        return "no, only one camera sees a face. move to the middle"
    return "no, I do not see a face"


def snapshot(cams, reply):
    """Save LEFT | RIGHT (as the stream shows them) with the reply and reason on top."""
    frames = [cv2.cvtColor(cams[i].capture_array("main"), cv2.COLOR_BGRA2BGR) for i in (1, 0)]
    img = np.hstack(frames)
    s = head_gate.state
    lines = [f"{time.strftime('%H:%M:%S')}  said: {reply}",
             f"head={'%.1f in' % s['head'] if s['head'] is not None else 'None'}  "
             f"{s['reason']}"[:150]]
    cv2.rectangle(img, (0, 0), (img.shape[1], 70), (0, 0, 0), -1)
    for k, line in enumerate(lines):
        cv2.putText(img, line, (10, 28 + 32 * k), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                    (255, 255, 255), 2)
    os.makedirs(CAPTURES, mode=0o700, exist_ok=True)
    os.chmod(CAPTURES, 0o700)
    path = os.path.join(CAPTURES, time.strftime("seeme_%Y%m%d_%H%M%S.jpg"))
    cv2.imwrite(path, img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    print(f"  saved {path}", flush=True)


def on_term(signum, frame):
    """systemd stop / poweroff sends SIGTERM: leave through the same clean path as Ctrl-C."""
    raise KeyboardInterrupt


def main():
    signal.signal(signal.SIGTERM, on_term)
    head_gate.MAX_IN = float(sys.argv[1]) if len(sys.argv) > 1 else 300.0
    print(f"mic: {vb.MIC or 'NOT FOUND'}   speaker: {vb.SPEAKER or 'NOT FOUND'}", flush=True)
    if vb.MIC is None:
        sys.exit("microphone not found - check `arecord -l`")
    vb.start_keep_awake()
    # Home = where the robot is when the program starts: a path left from before (it may
    # have been carried since) would send "home" somewhere else (Dec 11 2026).
    forget_path()
    handle = head_gate.start(quiet=True)
    server = cam_detect.Server(("", cam_detect.PORT), cam_detect.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    SetLogLevel(-1)
    model = Model(vb.MODEL_DIR)
    names = greeter.names_list()
    unknown = greeter.check_names(vb.MODEL_DIR)
    print(f"names: {', '.join(names) or '(none - add them to ' + greeter.NAMES_FILE + ')'}"
          + (f"   NOT in the speech model, cannot be heard: {', '.join(unknown)}"
             if unknown else ""), flush=True)
    # "home" and the stop words work in ANY mode (Dec 11 2026: "home" after "done playing"
    # was ignored); "come" only in play mode - it needs a player to go to.
    recs = {"cmd": KaldiRecognizer(model, vb.RATE, json.dumps(
                [QUESTION, SHUTDOWN, GO_HOME, NEW_HOME, *STOP_WORDS,
                 *(PLAY if greeter.KIDS else ()), "[unk]"])),
            "yesno": KaldiRecognizer(model, vb.RATE,      # + shut down: works in ANY mode
                                     json.dumps(greeter.YESNO_WORDS + [SHUTDOWN, "[unk]"])),
            "play": KaldiRecognizer(model, vb.RATE, json.dumps(
                [QUESTION, SHUTDOWN, "done playing", COME, GO_HOME, NEW_HOME, *STOP_WORDS,
                 "[unk]"])),
            # kids' catch game: any voice
            "catch": KaldiRecognizer(model, vb.RATE, json.dumps(
                [QUESTION, SHUTDOWN, *END_PLAY, *STOP_WORDS, "[unk]"])),
            "name": None}
    spoke = {"until": 0.0}

    def greet_say(text, **kw):
        vb.say(text, **kw)
        spoke["until"] = time.time() + 0.3       # + speaker tail

    spk_model = SpkModel(SPK_MODEL_DIR) if os.path.isdir(SPK_MODEL_DIR) else None
    print(f"voice prints: {'ON' if spk_model else 'OFF (no ' + SPK_MODEL_DIR + ')'}",
          flush=True)
    greeter.VOICE_ON["on"] = spk_model is not None
    recs["voice"] = KaldiRecognizer(model, vb.RATE, json.dumps([COME, GO_HOME, "[unk]"]))
    for k in ("play", "voice"):
        if spk_model:
            recs[k].SetSpkModel(spk_model)
    greet = greeter.Greeter(greet_say)
    mover = Mover(greet)
    rec_names = None
    mic = subprocess.Popen(["arecord", "-q", "-D", vb.MIC, "-f", "S16_LE", "-r",
                            str(vb.RATE), "-c", "1", "-t", "raw"], stdout=subprocess.PIPE)
    # Read the mic in its OWN thread, stamping each chunk: Dec 11 2026 the main loop
    # stopped reading while the robot spoke, the 64 KB pipe (~2 s) filled, arecord overran,
    # and the first word or two of every reply right after a prompt was lost ("go home
    # now" -> "now"). Now only audio recorded WHILE the robot spoke is thrown away.
    mic_q = queue.Queue()

    def mic_reader():
        while True:
            d = mic.stdout.read(vb.CHUNK)
            mic_q.put((time.time(), d))
            if not d:
                return

    threading.Thread(target=mic_reader, daemon=True).start()
    if greeter.KIDS:               # owner, Dec 12 2026: replaces "ready"
        greet_say(f"hi! I am {greeter.ROBOT_NAME}.")
        greet_say("we can play if you say, let's play")
    else:
        greet_say("ready")
    active = None
    print(f'Say: "{QUESTION}", or "{SHUTDOWN}" twice to power off  (max '
          f"{head_gate.MAX_IN:.0f} in; stream at http://robot.local:{cam_detect.PORT}/; "
          f"Ctrl-C to quit)", flush=True)
    shutdown_asked, power_off = 0.0, False
    diag_t, level = 0.0, 0
    try:
        while True:
            t_chunk, data = mic_q.get()
            if not data:
                sys.exit("microphone stream ended - check the mic device")
            greet.tick()
            if greet.want == "chase" and not mover.busy():
                mover.start("chase")
            elif greet.want == "stop":
                mover.stop()
            greet.want = None
            while mover.events:
                greet.event(mover.events.pop(0))
            fin = mover.finished()
            if fin:
                print(f"[move] {fin[0]} finished: {fin[1]}", flush=True)
                reply = move_reply(*fin, greet.player or "")
                if fin[0] == "chase" and greet.mode == "catch":
                    greet.game_over(reply)      # the game cannot go on without the motors
                elif reply:
                    greet_say(reply)
            if t_chunk <= spoke["until"]:
                # Recorded while the robot was talking: drop it, or a prompt that SAYS a
                # phrase ("say, come to me") would be heard as the answer.
                active = None                    # and start the next phrase fresh
                continue
            g = greet.grammar()
            if g == "name" and rec_names != greeter.names_list():   # names may change
                rec_names = greeter.names_list()
                recs["name"] = KaldiRecognizer(model, vb.RATE,
                                               json.dumps(rec_names + ["[unk]"]))
            if g != active:                  # new conversation step: start listening fresh
                active = g
                recs[g].Reset()
            rec = recs[g]
            level = max(level, int(np.abs(np.frombuffer(data, dtype=np.int16)).max()))
            if time.time() - diag_t >= 5 and g == "yesno":
                # Dec 11 2026: "yes" twice, nothing at all recognised: is the loop behind
                # the mic (lag), and does the mic hear anything (peak of 32767)?
                print(f"  [mic] yesno: lag {time.time() - t_chunk:.2f} s, queue "
                      f"{mic_q.qsize()}, peak {level}", flush=True)
                diag_t, level = time.time(), 0
            if not rec.AcceptWaveform(data):
                if g == "yesno":       # a yes/no needs no end-of-phrase pause: take the
                    part = json.loads(rec.PartialResult()).get("partial", "")   # partial
                    if set(part.split()) & set(greeter.YESNO_WORDS):
                        print(f"heard (yesno, partial): {part}", flush=True)
                        greet.heard(part.split())
                        rec.Reset()
                continue
            res = json.loads(rec.Result())
            text, spk = res.get("text", ""), res.get("spk")
            if g in ("cmd", "catch") and text:   # Dec 11 2026: "start here" got no response and
                print(f"  heard ({g}): {text!r}", flush=True)    # nothing showed in the log
            if g == "voice":     # Dec 11 2026: the lesson heard NOTHING once - log everything
                print(f"  voice result: {text!r} spk_frames {res.get('spk_frames')}", flush=True)
            words = text.split()
            if g == "play" and any(p in text for p in PLAYER_ONLY) and spk_model:
                ok, score = greet.voice_check(spk)
                stxt = "no print" if score is None else f"{score:.2f}"
                print(f"heard (play): {text}   voice {stxt} vs {greeter.VOICE_MATCH} -> "
                      f"{'PLAYER' if ok else 'IGNORED'}", flush=True)
                if not ok:
                    rec.Reset()
                    continue
            again = (time.time() - shutdown_asked <= SHUTDOWN_WINDOW_S
                     and words in (["down"], ["shut"]))   # Dec 11 2026: the second
            if SHUTDOWN in text or again:                 # "shut down" came out as 'down'
                print(f"heard: {text}", flush=True)
                mover.stop()
                # end the game / question NOW and ask nothing for a while: Dec 11 2026 the
                # grammar switched right after "say it again" (game ending 3 s later;
                # "want to play?" for legs in view) and the second "shut down" was lost
                if greeter.KIDS:
                    greet.game_over(None)
                if time.time() - shutdown_asked <= SHUTDOWN_WINDOW_S:
                    greet_say("powering off. when the light turns red, switch me off")   # Pi 5 LED
                    power_off = True
                    break
                shutdown_asked = time.time()
                greet_say("say it again to power off")
                rec.Reset()
                continue
            if g == "catch" and "playing" in words:          # "stop/done playing"
                print(f"heard: {text} -> game over", flush=True)
                mover.stop()
                greet.game_over("thank you for playing!")
                rec.Reset()
                continue
            if g == "cmd" and greeter.KIDS and any(p in text for p in PLAY):
                print(f"heard: {text} -> CATCH", flush=True)
                greet.play_request()
                rec.Reset()
                continue
            if g == "catch" and any(w in words for w in STOP_WORDS):
                print(f"heard: {text} -> STOP, game over", flush=True)
                mover.stop()
                greet.game_over("okay, I stopped")
                rec.Reset()
                continue
            if g == "catch" and (set(words) & greeter.DONE_WORDS or words == ["down"]):
                # Dec 11 2026: "done playing" came out as just 'down' - accept that too
                # (a half-heard "shut down" ending the game is harmless)
                greet.heard(["done"] if words == ["down"] else words)
                rec.Reset()
                continue
            if mover.busy() and any(w in words for w in STOP_WORDS):
                print(f"heard: {text} -> STOP", flush=True)
                mover.stop()
                rec.Reset()
                continue
            if g in ("play", "cmd") and NEW_HOME in text:
                print(f"heard: {text}", flush=True)
                if mover.busy():
                    print("  (moving - ignored)", flush=True)
                else:
                    forget_path()
                    greet_say("okay, this is my new home")
                rec.Reset()
                continue
            if g in ("play", "cmd") and (GO_HOME in text or (g == "play" and COME in text)):
                print(f"heard (play): {text}", flush=True)
                kind = "come" if COME in text else "home"
                if mover.busy():
                    print("  (already moving)", flush=True)
                else:
                    greet_say("coming" if kind == "come" else "going home")
                    mover.start(kind)
                rec.Reset()
                continue
            if g == "play" and "done playing" in text:
                print(f"heard (play): {text}", flush=True)
                greet.heard(text.split())
                rec.Reset()
                continue
            if g not in ("cmd", "play", "catch"):
                if text:                      # log [unk] too: shows the mic heard SOMETHING
                    print(f"heard ({g}): {text}" + (" [voice]" if spk else ""), flush=True)
                    greet.heard(text.split(), spk)
                    rec.Reset()
                continue
            if QUESTION not in text:
                continue
            s = head_gate.state
            print(f"heard: {text}   -> head={s['head']}  ({s['reason']})", flush=True)
            reply = answer(greet)
            try:
                snapshot(handle[0], reply)
            except Exception as e:                     # never let a snapshot stop the Q&A
                print(f"  snapshot failed: {e}", flush=True)
            greet_say(reply)
            rec.Reset()
    except KeyboardInterrupt:
        pass
    finally:
        if mover.busy():
            mover.stop()
            try:
                mover.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                mover.proc.kill()
        if mover.proc is not None:
            vb.pull_down()
        mic.terminate()
        server.shutdown()
        head_gate.shutdown(handle)
    if power_off:
        print("POWER OFF: sudo systemctl poweroff", flush=True)
        subprocess.run(["sudo", "-n", "systemctl", "poweroff"], check=False)


if __name__ == "__main__":
    main()
