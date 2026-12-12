#!/usr/bin/env python3
"""Greeting new and known people - the conversation part of head_voice.py.

KIDS = True (owner, Dec 11 2026: "a more informal approach for young kids") replaces
everything below with a game of CATCH - no faces, names or voice prints:
    legs in view LEGS_S (and not asked in ASK_AGAIN_S):
        "hi! my name is Robbie. do you want to play?"   yes -> catch; no/nothing -> later
    catch: "yay! I am going to catch you!" - come_home.py chase drives to the legs, stops
        ~1 ft from the toes ("got you! run away!"), waits for the legs to move away or
        sideways, chases again, faster when they are far. More legs than at the start
        -> "hi! do you want to play too?" (it always chases the NEAREST legs).
    ends on: any stop word (any voice), "done playing", nobody seen GAME_LOST_S.
    "shut down" twice and "see me" work as always.
The face greeting (KIDS = False):

    unknown face, too small to learn (> ~4-6 ft):
        "come closer so I can recognize you"          (at most every PROMPT_AGAIN_S)
        then, while they stay unknown and too far, "closer" every COACH_S - or "a little
        closer" once the face is NEAR_FRAC of the way there - up to COACH_MAX times
    unknown face close enough (right-camera face >= head_gate.REC_MIN_W px) for LEARN_S:
        "look me right in the eye" + "now slowly turn your head. this takes about 20 seconds"
                                         -> 20 samples, kept IN MEMORY only
        "I recognize your face. what is your name?"
        name heard (from the names list)  -> "did you say NAME?"
        "yes" -> saved to ~/faces/NAME.npy (added to, if NAME exists) -> "nice to meet you NAME"
        "no" / nothing -> asks once more, then gives up and FORGETS the samples
    known face: "hello NAME", at most every GREET_AGAIN_S per person.
    a STANDING person walking toward the robot, or standing close with the body cut off at
    the top of the frame, and no face in view (head_gate.people, Hailo):
        "hello. please kneel down so I can see your face"   (at most every PROMPT_AGAIN_S)
      ... unless that person was just recognised or met and has not left (someone - face
      or body - in view with no gap over LEFT_S): then once "NAME, do you want to play
      with me?" instead (owner, Dec 11 2026: standing up after meeting it got "kneel").
        "yes" -> PLAY mode: "yay. let's play." then, SLOWLY (PLAY_WPM, word gaps),
        "when you are finished, say, done playing" (owner: at normal speed it could not be
        understood). Stays in play mode (no greeting/kneel prompts; "see me" and "shut
        down" still work) until "done playing" -> "thank you for playing, NAME". "no" or
        no answer in ANSWER_S -> "okay, maybe later".  (owner, Dec 11 2026)
        In play mode the biggest person box (legs) IS the player - no face needed: it is
        labelled NAME on the stream, "see me" answers from it, and if it is gone LOST_S
        "NAME, where did you go?" ... back -> "there you are, NAME".
        Assumes one person in view: with two, the bigger (nearer) box is "the player".
    VOICE (owner, Dec 11 2026: "current player only"): in play mode, commands count only
    in the PLAYER's voice, so a grown-up can say "come" while teaching without the robot
    moving. Stop words always work for anyone (head_voice.py). A player with no voice
    print is taught one when play starts: "say, come to me" / "say, go home now", twice each - the same
    words later checked (text-dependent prints are far better for half-second words).
    Prints: ~/faces/NAME.voice.npy (Vosk x-vectors, Pi only, never in git).

NAMES: Vosk can only pick out words it is told to expect, so names come from a list:
~/faces/names.txt, one name per line (Pi only, never in git), plus everyone already
enrolled. A name the small Vosk model has never heard of cannot be recognised at all;
check_names() reports those at startup.

Face data is biometric, and the people greeted may be children: samples are written to
disk only after a name has been said AND confirmed with "yes". Owner's decision Dec 11 2026.

Prompts never contain a word the active grammar listens for (the mic hears the speaker):
asking for a name says no name; "did you say NAME?" is answered with a yes/no grammar.
"""
import math
import os
import time

import head_gate
import voice_bottle as vb

NAMES_FILE = os.path.join(head_gate.FACES_DIR, "names.txt")
PROMPT_AGAIN_S = 30      # "come closer ..." at most this often
GREET_AGAIN_S = 300      # "hello NAME" at most this often per person
UNKNOWN_FAR_S = 2.0      # an unknown face must be there this long before the prompt
COACH_S = 4.0            # then "closer" this often while still too far ...
COACH_MAX = 8            # ... at most this many times per approach
NEAR_FRAC = 0.7          # face >= this x REC_MIN_W: "a little closer"
LEARN_AFTER_S = 1.0      # ... and close + unknown this long before learning starts
LEARN_SAY_S = 20         # spoken estimate: 20 samples took 21 s in the first real run
LEARN_TIMEOUT_S = 40     # give up collecting samples after this
ANSWER_S = 10            # time to say the name / yes-no
STALE_S = 1.5
COME, GO_HOME = "come to me", "go home now"   # Dec 11 2026: one word ("come") is too
                         # short for Vosk to make a voice print at all; 3 words give ~90 frames
VOICE_STEPS = (COME, COME, GO_HOME, GO_HOME)   # each phrase twice in a row (owner)
VOICE_MATCH = 0.50       # cosine similarity to the best stored print; TUNE from the logged
                         # scores (owner's vs player's) - a starting guess
VOICE_ADD = 0.70         # accepted with at least this: keep it as one more print
VOICE_MAX = 30
VOICE_ON = {"on": False}  # set by head_voice.py when the speaker model is loaded
YES = {"yes", "yeah", "yep", "sure", "okay"}
NO = {"no", "nope"}
YESNO_WORDS = sorted(YES | NO)
PLAY_WPM, PLAY_GAP = 100, 12     # slow, with 120 ms between words
LOST_S = 3.0             # in play: no person box this long -> "where did you go?"
F_PX = 720               # px focal length, 1280-wide frame (stereo fit ~711-722); bearing only
LEFT_S = 5.0             # nobody (face or body) in view this long = the known person left
KIDS = True              # catch game for young kids instead of the face greeting
ROBOT_NAME = "Robbie"
LEGS_S = 1.0             # legs in view this long before asking (no flicker)
ASK_AGAIN_S = 30         # "do you want to play?" at most this often
GAME_LOST_S = 30         # nobody in view this long ends the game
DONE_WORDS = {"done", "playing", "finished"}   # ends the game ("done playing", "all done")
KID = "friend"           # what the player is called in kids mode ("yes, friend, I see ...")


def bearing_of(x):
    """Degrees right of straight ahead for an x pixel of the RIGHT camera's MAIN frame."""
    return math.degrees(math.atan2(x - head_gate.MAIN[0] / 2, F_PX))


def names_list():
    names = set(head_gate.load_gallery())
    try:
        with open(NAMES_FILE) as f:
            names |= {ln.strip().lower() for ln in f if ln.strip().isalpha()}
    except OSError:
        pass
    return sorted(names)


def check_names(model_dir):
    """Names the Vosk model's vocabulary does not contain (cannot be recognised)."""
    words_file = os.path.join(model_dir, "graph", "words.txt")
    if not os.path.isfile(words_file):
        return []
    with open(words_file) as f:
        vocab = {ln.split()[0] for ln in f if ln.strip()}
    return [n for n in names_list() if n not in vocab]


class Greeter:
    """Call tick() every audio chunk and heard(words) for each recognised phrase.
    grammar() says which words the main loop's recogniser should listen for now:
    "cmd" (see me / shut down), "name" (names_list) or "yesno"."""

    def __init__(self, say):
        self._say = say
        self.spoke = 0.0
        self.mode = "idle"            # idle | learning | ask_name | confirm
        self.t = 0.0                  # when the current mode started
        self.far_since = self.close_since = None
        self.last_prompt = float("-inf")
        self.last_coach, self.coached = 0.0, 0
        self.last_cannot = float("-inf")
        self.last_kneel = float("-inf")
        self.known = None             # name of the person recognised/met and still here
        self.asked_play = False
        self.anyone_seen = 0.0
        self.player = None
        self.vstep, self.vsamples = 0, []
        self.lost_said = False   # own timer: sharing last_prompt silenced it
        self.want = None         # kids mode: "chase" / "stop" for head_voice's Mover
        self.legs_since, self.more_since, self.fewer_since = None, None, None
        self.last_ask, self.too_ask, self.n_play = float("-inf"), float("-inf"), 0
        self.greeted = {}
        self.candidate = None
        self.tries = 0

    def say(self, text, **kw):
        self._say(text, **kw)
        self.spoke = time.time()      # answer clocks start when the robot STOPS talking

    def _waited(self, now):
        return now - max(self.t, self.spoke)

    def grammar(self):
        return {"ask_name": "name", "confirm": "yesno", "play_ask": "yesno",
                "play": "play", "voice": "voice", "kid_ask": "yesno",
                "catch": "catch"}.get(self.mode, "cmd")

    # --- voice prints ---------------------------------------------------------------
    @staticmethod
    def _voice_path(name):
        return os.path.join(head_gate.FACES_DIR, f"{name}.voice.npy")

    def voices(self, name):
        import numpy as np
        try:
            return np.load(self._voice_path(name))
        except (OSError, ValueError):
            return None

    def _save_voice(self, name, vecs):
        import numpy as np
        old = self.voices(name)
        arr = np.asarray(vecs, dtype=np.float32)
        if old is not None:
            arr = np.concatenate([old, arr])[-VOICE_MAX:]
        os.makedirs(head_gate.FACES_DIR, mode=0o700, exist_ok=True)
        np.save(self._voice_path(name), arr)

    def voice_check(self, spk):
        """(accepted, score) for a play-mode command. No print yet -> accepted (score None).
        No x-vector (utterance too short) -> refused."""
        import numpy as np
        prints = self.voices(self.player) if self.player else None
        if prints is None:
            return True, None
        if not spk:
            return False, 0.0
        v = np.asarray(spk, dtype=np.float32)
        v /= np.linalg.norm(v) or 1
        p = prints / np.maximum(np.linalg.norm(prints, axis=1, keepdims=True), 1e-9)
        score = float(np.max(p @ v))
        if score >= VOICE_ADD:
            self._save_voice(self.player, [spk])
        return score >= VOICE_MATCH, score

    def _voice_prompt(self):
        i = self.vstep
        if i > 0 and VOICE_STEPS[i] == VOICE_STEPS[i - 1] and self.tries == 0:
            self.say("again")
        else:
            self.say(f"say, {VOICE_STEPS[i]}", wpm=PLAY_WPM, gap=PLAY_GAP)

    def _start_play(self):
        print(f"[greet] PLAY with {self.player}", flush=True)
        self._set("play")
        self.play_seen = time.time()
        self.say("now we can play." if self.vsamples else "yay. let's play.")
        self.say("when you are finished, say, done playing.", wpm=PLAY_WPM, gap=PLAY_GAP)

    def _voice_next(self):
        self.vstep += 1
        self.tries = 0
        if self.vstep < len(VOICE_STEPS):
            self._voice_prompt()
            return
        if len(self.vsamples) >= 2:
            self._save_voice(self.player, self.vsamples)
            print(f"[greet] voice print saved for {self.player} "
                  f"({len(self.vsamples)} samples)", flush=True)
            self.say("thank you. now I know your voice")
        else:
            print(f"[greet] voice print FAILED for {self.player}", flush=True)
            self.say("I could not learn your voice. I will listen to everyone")
        self._start_play()

    def _set(self, mode):
        self.mode, self.t = mode, time.time()
        head_gate.people["who"] = self.player if mode in ("play", "catch") else None
        self.lost_said = False

    def player_seen(self):
        """In play mode: (name, degrees right of straight ahead) of the player's body, or None."""
        p = head_gate.people
        if self.mode not in ("play", "catch") or not p["box"] or time.time() - p["t"] >= STALE_S:
            return None
        if self.mode == "catch" and p["score"] < head_gate.SURE_SCORE:
            return None                  # never chase a weak (couch) detection
        x0, _, x1, _ = p["box"]
        cx = (x0 + x1) / 2 - head_gate.MAIN[0] / 2
        return self.player, math.degrees(math.atan2(cx, F_PX))

    def _forget(self, why):
        head_gate.cancel_enroll()
        self.candidate, self.tries = None, 0
        print(f"[greet] forgot the samples ({why})", flush=True)
        self._set("idle")

    def tick(self):
        now = time.time()
        s = head_gate.state
        fresh = now - s["t"] < STALE_S
        p = head_gate.people
        body = bool(p["box"]) and now - p["t"] < STALE_S
        if KIDS:
            return self._kids_tick(now, body and p["score"] >= head_gate.SURE_SCORE)
        if body or (fresh and s["head"] is not None):
            self.anyone_seen = now
        elif self.known and now - self.anyone_seen > LEFT_S:
            print(f"[greet] {self.known} left", flush=True)
            self.known, self.asked_play = None, False
        if fresh and s["name"]:
            if s["name"] != self.known:
                self.asked_play = False
            self.known = s["name"]
        if self.mode == "play":
            if body:
                self.play_seen = now
                if self.lost_said:
                    self.lost_said = False
                    self.say(f"there you are, {self.player}")
            elif not self.lost_said and now - getattr(self, "play_seen", now) > LOST_S:
                self.lost_said = True
                self.say(f"{self.player}, where did you go?")
            return
        if self.mode == "idle":
            if not (fresh and s["head"] is not None):
                self.far_since = self.close_since = None
                if self.known:                  # the person we just met, standing up
                    if body and not self.asked_play:
                        self.asked_play = True
                        print(f"[greet] {self.known} standing, no face -> play?", flush=True)
                        self.player, self.tries = self.known, 0
                        self._set("play_ask")
                        self.say(f"{self.known}, do you want to play with me?")
                    return
                if (body
                        and (p["approach"] or p["standing_close"])
                        and now - self.last_kneel > PROMPT_AGAIN_S):
                    self.last_kneel = now
                    why = "approaching" if p["approach"] else "standing close"
                    print(f"[greet] person {why}, no face -> kneel", flush=True)
                    self.say("hello. please kneel down so I can see your face")
                return
            if s["name"]:
                self.far_since = self.close_since = None
                if now - self.greeted.get(s["name"], 0) > GREET_AGAIN_S:
                    self.greeted[s["name"]] = now
                    self.say(f"hello {s['name']}")
                return
            if s["face_w"] >= head_gate.REC_MIN_W:          # close enough to learn
                self.close_since = self.close_since or now
                if now - self.close_since >= LEARN_AFTER_S and not self._can_learn(now):
                    return
                if now - self.close_since >= LEARN_AFTER_S:
                    head_gate.start_enroll("_new", autosave=False)
                    self._set("learning")
                    self.say("look me right in the eye")
                    self.say(f"now slowly turn your head. this takes about {LEARN_SAY_S} seconds")
                return
            self.close_since = None
            self.far_since = self.far_since or now
            if now - self.far_since < UNKNOWN_FAR_S:
                return
            if now - self.last_prompt > PROMPT_AGAIN_S:
                self.last_prompt = self.last_coach = now
                self.coached = 0
                self.say("come closer so I can recognize you")
            elif now - self.last_coach >= COACH_S and self.coached < COACH_MAX:
                self.last_coach = now
                self.coached += 1
                near = s["face_w"] >= NEAR_FRAC * head_gate.REC_MIN_W
                self.say("a little closer" if near else "closer")
        elif self.mode == "learning":
            if head_gate.enroll["ready"] is not None:
                if not names_list():
                    self.say("I do not know any names yet. ask a grown up to add yours")
                    self._forget("no names list")
                    return
                self.tries = 0
                self._set("ask_name")
                self.say("I recognize your face. what is your name?")
            elif now - self.t > LEARN_TIMEOUT_S:
                self.say("I lost your face. come back closer")
                self._forget("learning timed out")
        elif self.mode == "voice" and self._waited(now) > ANSWER_S:
            if self.tries == 0:
                self.tries = 1
                self._voice_prompt()
            else:
                self._voice_next()            # skip this word
        elif self.mode == "play_ask" and self._waited(now) > ANSWER_S:
            if self.tries == 0:               # Dec 11 2026: a "yes" went unheard once
                self.tries = 1
                self.say(f"{self.player}, do you want to play with me? say yes, or no")
            else:
                self._play_no()
        elif self.mode in ("ask_name", "confirm") and self._waited(now) > ANSWER_S:
            self._retry()

    # --- kids mode: catch ----------------------------------------------------------------
    def _kids_tick(self, now, legs):
        n = head_gate.people["n"] if legs else 0
        if self.mode == "idle":
            self.legs_since = (self.legs_since or now) if legs else None
            if legs and now - self.legs_since >= LEGS_S and now - self.last_ask > ASK_AGAIN_S:
                print("[kids] legs -> play?", flush=True)
                self.last_ask, self.tries = now, 0
                self._set("kid_ask")
                self.say(f"hi! I am {ROBOT_NAME}.")       # two phrases: a pause between
                self.say("do you want to play?")          # (owner); slow speech took 9 s
        elif self.mode == "kid_ask" and self._waited(now) > ANSWER_S:
            if self.tries == 0:
                self.tries = 1
                self.say("do you want to play? say yes, or no")
            else:
                self.game_over("okay, maybe later")
        elif self.mode == "catch":
            if legs:
                self.play_seen = now
                if self.lost_said:
                    self.lost_said = False
                    self.say("there you are!")
            elif now - self.play_seen > GAME_LOST_S:
                self.game_over("bye bye. come back soon")
                return
            elif not self.lost_said and now - self.play_seen > LOST_S:
                self.lost_said = True
                self.say("where did you go?")
            if n > self.n_play:               # someone new, there for LEGS_S
                self.fewer_since = None
                self.more_since = self.more_since or now
                if now - self.more_since >= LEGS_S:
                    self.n_play, self.more_since = n, None
                    print(f"[kids] {n} people -> play too?", flush=True)
                    self.too_ask = now
                    self.say("hi! do you want to play too?", wpm=PLAY_WPM, gap=PLAY_GAP)
            elif 0 < n < self.n_play:         # someone left (not just a missed frame; n = 0
                # is "nobody in view" - Dec 11 2026 that dropped the count to 0, and the
                # player coming back got "do you want to play too?")
                self.more_since = None
                self.fewer_since = self.fewer_since or now
                if now - self.fewer_since >= LEFT_S:
                    self.n_play, self.fewer_since = n, None
            else:
                self.more_since = self.fewer_since = None

    def _start_catch(self):
        print("[kids] CATCH", flush=True)
        self.player = KID
        self._set("catch")
        self.play_seen = time.time()
        self.n_play = max(1, head_gate.people["n"])
        self.more_since = self.fewer_since = None
        self.want = "chase"
        self.say("yay! I am going to catch you!", wpm=PLAY_WPM, gap=PLAY_GAP)

    def game_over(self, text):
        """End the game (or the question): head_voice stops the Mover on want == "stop"."""
        if self.mode in ("kid_ask", "catch"):
            print(f"[kids] game over: {text}", flush=True)
        if self.mode == "catch":
            self.want = "stop"
        self.last_ask = time.time()
        self._set("idle")
        self.legs_since = None
        if text:
            self.say(text)

    def event(self, kind):
        """From the chase: caught them / could not catch them."""
        if self.mode != "catch":
            return
        if kind in ("blocked", "stuck"):
            if time.time() - getattr(self, "last_blocked", 0) > 15:
                self.last_blocked = time.time()
                self.say("oops! something is in my way")
            return
        self.say("got you! run away!" if kind == "caught" else "you are too fast for me!")

    def _can_learn(self, now):
        """Learning needs the SFace model and at least one name to listen for. Dec 11 2026:
        without the model it 'learned' for 40 s, collected nothing, and looped."""
        missing = ("my face learning model is missing"
                   if not os.path.isfile(head_gate.REC_MODEL)
                   else "I do not know any names yet" if not names_list() else None)
        if missing and now - self.last_cannot > PROMPT_AGAIN_S:
            self.last_cannot = now
            print(f"[greet] cannot learn: {missing}", flush=True)
            self.say(f"hello. {missing}. ask a grown up to help")
        return missing is None

    def _retry(self):
        self.tries += 1
        if self.tries >= 2:
            self.say("sorry, I did not get your name. ask a grown up to help")
            self._forget("no confirmed name")
        else:
            self._set("ask_name")
            self.say("please tell me your name again")

    def _play_no(self):
        self.tries = 0
        self._set("idle")
        self.say("okay, maybe later")

    def heard(self, words, spk=None):
        if self.mode == "kid_ask":
            if YES & set(words):
                self._start_catch()
            elif NO & set(words):
                self.game_over("okay, maybe later")
        elif self.mode == "catch":
            if DONE_WORDS & set(words):
                self.game_over("thank you for playing!")
            elif time.time() - self.too_ask < ANSWER_S + 5 and YES & set(words):
                self.too_ask = float("-inf")
                self.say("yay! I will catch you too!")
        elif self.mode == "voice":
            want = VOICE_STEPS[self.vstep]
            # Any of the phrase's words will do: the print is HOW it sounds, not what was
            # said (Dec 11 2026: "now", "to me", "home now" were all thrown away).
            if set(words) & set(want.split()):
                if spk:
                    self.vsamples.append(spk)
                    self._voice_next()
                else:                          # heard the word but too short to print
                    print("[greet] no voice print in that one (too short)", flush=True)
                    self._voice_prompt()
        elif self.mode == "play_ask":
            if YES & set(words):
                self.tries = 0
                self.vstep, self.vsamples = 0, []
                if self.voices(self.player) is None and VOICE_ON["on"]:
                    self._set("voice")
                    self.say("first, teach me your voice.")
                    self._voice_prompt()
                else:
                    self._start_play()
            elif NO & set(words):
                self._play_no()
        elif self.mode == "play":
            if "done" in words:
                print(f"[greet] play over ({self.player})", flush=True)
                self._set("idle")
                self.say(f"thank you for playing, {self.player}")
        elif self.mode == "ask_name":
            names = [w for w in words if w in names_list()]
            if names:
                self.candidate = names[0]
                self._set("confirm")
                self.say(f"did you say {self.candidate}?")
        elif self.mode == "confirm":
            if YES & set(words):
                path = head_gate.save_samples(self.candidate, head_gate.enroll["ready"])
                print(f"[greet] saved {path}", flush=True)
                head_gate.enroll["ready"] = None
                self.greeted[self.candidate] = time.time()
                self.known, self.asked_play = self.candidate, False
                self.say(f"nice to meet you {self.candidate}")
                self.candidate, self.tries = None, 0
                self._set("idle")
            elif NO & set(words):
                self._retry()
