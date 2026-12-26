#!/usr/bin/env python3
"""tiktok-nudge: phones you after about 10 min of TikTok, and again after 5 more.

Two signals from the iPhone (Shortcuts automations), each covering the other's blind spot; both work anywhere:
  /open /close  exact, but iOS sends nothing when the phone is locked with TikTok in front, so a clock alone overcounts.
  /buzz         the Buzzkill app notifies after every 5 min of real use (Apple's Screen Time count), so a locked phone
                does not count. But it follows the day's total, comes 0-2.5 min late, and some alerts never come.
So the minutes between two pings are measured with open/close, and each alert proves that they were real use:
  up to 7.5 min of open time since the last alert   all of it was use (5 + late)
  up to 12.5 min                                    one alert was lost: still all use (at the start of a sitting: 5)
  more                                              the phone was locked for a while: new sitting, 5 min so far
Calls come at 10 min and 5 min after that. If an alert finds the call at most 3 min away it is timed exactly;
if it is further away the next alert decides, because the phone may be locked meanwhile. The 2nd call always needs an
alert after the 1st. Closing TikTok for 5 min starts a new sitting; a shorter close pauses the count.

Endpoints (GET or POST, secret token in the path):
  /<token>/open  /close          TikTok was opened or closed
  /<token>/buzz                  one Buzzkill notification
  /<token>/pass?min=45           no calls for that long (min=0 cancels)
  /<token>/status  /events?n=60  what it thinks is going on, and the latest log lines
  /<token>/testmode?on=1|0       alerts may come seconds apart, and no call is placed (a "would_call" event is
                                 logged instead); switches itself off after 2 h
Settings come from the environment; see nudge.env.example.
"""
import hmac, json, os, shlex, subprocess, threading, time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

TOKEN = os.environ["NUDGE_TOKEN"]
if len(TOKEN) < 16:
    raise SystemExit("NUDGE_TOKEN must be at least 16 characters, e.g. from: openssl rand -hex 16")
DATA = os.environ.get("DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
CALL_AFTER = float(os.environ.get("CALL_AFTER_MIN", "10")) * 60
REPEAT_AFTER = float(os.environ.get("REPEAT_AFTER_MIN", "5")) * 60   # at least this long between calls
MAX_CALLS = int(os.environ.get("MAX_CALLS", "2"))                     # per sitting
TEST_TTL = 2 * 3600
STALE = 3 * 3600      # an open with no close after 3 h is assumed lost (missed close event)
CALL = shlex.split(os.environ["CALL_CMD"])      # run with the spoken message as its last argument
SAY_FIRST = os.environ.get("SAY_FIRST") or ("Hey. You have been on TikTok for about {minutes} minutes. "
                                            "Just checking in. Is this a real break, or time to put it down?")
SAY_AGAIN = os.environ.get("SAY_AGAIN") or ("Me again. That is about {minutes} minutes of TikTok now. "
                                            "Maybe close it and do something you will feel good about.")
LOG = os.path.join(DATA, "sessions.jsonl")
PAUSED = os.path.join(DATA, "PAUSED")   # if this file exists, no real calls are ever placed

BUZZ_MIN = float(os.environ.get("BUZZ_MIN", "5"))                     # minutes of TikTok per Buzzkill notification
BUZZ_GAP = 20 * 60.0                                                  # only used if the open ping was lost
BUZZ_BURST = 60.0                                                     # closer than this = a repeat, not use
BUZZ_LATE = 180.0                                                     # an alert can trail the use it reports by this much
ONE_ALERT = BUZZ_MIN * 60 + 150.0                                     # open time that one alert can explain
TWO_ALERTS = 2 * BUZZ_MIN * 60 + 150.0                                # the same when one was lost in between
MAX_WAIT = float(os.environ.get("MAX_WAIT_MIN", "3")) * 60            # longest a 1st call is timed without a new alert
BREAK = float(os.environ.get("BREAK_MIN", "5")) * 60                  # closed this long = a real break: start over
TICK = 5.0                                                            # how often a waiting call is checked


lock = threading.RLock()
# opened: start of the current open stretch (None = closed). used: seconds proven by alerts in this sitting.
# since: open seconds after the last alert, before this stretch. due: value of open_since() at which to call.
state = {"opened": None, "closed": 0.0, "pass_until": 0.0, "test_until": 0.0, "orphan_close": 0.0,
         "used": 0.0, "since": 0.0, "mark": 0.0, "due": None, "calls": 0, "called_at": 0.0, "last_buzz": 0.0}
LATE_OPEN = 3.0    # an open this soon after an unmatched close: the two pings swapped places on the way, ignore it
recent = deque(maxlen=300)


def testing():
    return time.time() < state["test_until"]


def log(**kw):
    kw["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    kw["t"] = round(time.time(), 1)
    if testing() and "test" not in kw:
        kw["test"] = True
    recent.append(kw)
    with open(LOG, "a") as f:
        f.write(json.dumps(kw) + "\n")


def load_recent():
    try:
        with open(LOG) as f:
            for line in f.readlines()[-300:]:
                try:
                    recent.append(json.loads(line))
                except ValueError:
                    pass
    except FileNotFoundError:
        pass


def mins(sec):
    return int(round(sec / 60))


def new_sitting():
    state.update(used=0.0, since=0.0, mark=time.time(), due=None, calls=0, called_at=0.0)


def open_since(now):
    """Seconds TikTok has been open since the last alert (or since the sitting began)."""
    return state["since"] + (now - state["mark"] if state["opened"] is not None else 0.0)


def ticker():
    while True:
        time.sleep(TICK)
        try:
            tick()
        except Exception as e:                # one error must not end the watch for good
            log(event="error", where="tick", error=repr(e)[:200])


def tick():
    """Place a waiting call once its time has come, if TikTok is open."""
    with lock:
        if state["due"] is not None and state["opened"] is not None and open_since(time.time()) >= state["due"]:
            place()


def place():
    """Ring now, unless a pass is on or the sitting has had its calls. Call with the lock held."""
    now = time.time()
    state["due"] = None
    if now < state["pass_until"] or state["calls"] >= MAX_CALLS:
        return False
    state["calls"] += 1
    state["called_at"] = state["used"] + open_since(now)
    threading.Thread(target=fire, args=(state["calls"], round(state["called_at"] / 60, 1), testing()), daemon=True).start()
    return True


def do_buzz():
    """One Buzzkill notification: the open time since the last one was real use."""
    with lock:
        now, test, five = time.time(), testing(), BUZZ_MIN * 60
        gap = now - state["last_buzz"]
        if gap < BUZZ_BURST and not test:
            log(event="buzz_ignored", gap_s=round(gap))
            return "ignored (too soon)"
        state["last_buzz"] = now
        just_closed = state["opened"] is None and now - state["closed"] < BUZZ_LATE
        if state["opened"] is None and not just_closed:       # an alert means TikTok is open: the open ping was lost
            if gap > BUZZ_GAP:
                new_sitting()
            state.update(opened=now, mark=now, since=five)
        seg = five if test else open_since(now)
        if seg <= ONE_ALERT:
            state["used"] += seg
        elif seg <= TWO_ALERTS:
            state["used"] += seg if state["used"] else five
        else:
            new_sitting()
            state["used"] = five
        state.update(since=0.0, mark=now, due=None)
        used = state["used"]
        log(event="buzz", open_since=round(seg / 60, 1), minutes=round(used / 60, 1), calls=state["calls"])
        said = f"{used / 60:.1f} min"
        if state["calls"] >= MAX_CALLS or now < state["pass_until"]:
            return said
        wait = (state["called_at"] + REPEAT_AFTER if state["calls"] else CALL_AFTER) - used
        if wait <= 0 and not just_closed:
            return said + (", calling" if place() else "")
        if wait <= MAX_WAIT or state["calls"]:
            state["due"] = max(0.0, wait)
            log(event="call_waits", seconds=round(state["due"]), closed=just_closed)
            return said + ", call waits"
        return said


def fire(n, m, test):
    if test or os.path.exists(PAUSED):
        log(event="would_call", n=n, minutes=m, paused=not test)
        return
    msg = (SAY_FIRST if n == 1 else SAY_AGAIN).replace("{minutes}", str(mins(m * 60)))
    try:
        r = subprocess.run([*CALL, msg], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        log(event="call_failed", n=n, minutes=m, error=repr(e)[:200])
        return
    log(event="call", n=n, minutes=m, rc=r.returncode, out=(r.stdout + r.stderr).strip()[-200:])


def do_open():
    with lock:
        now = time.time()
        if now - state["orphan_close"] < LATE_OPEN:
            log(event="open_late_ignored")
            return "ignored (late)"
        if state["opened"] is not None and now - state["opened"] < STALE:
            log(event="open_again", open_minutes=round((now - state["opened"]) / 60, 1))
            return "already open"             # duplicate open: keep the original start
        if state["opened"] is not None or now - state["closed"] >= BREAK:
            new_sitting()
        state.update(opened=now, mark=now, closed=0.0)
        log(event="open")
        return "opened"


def do_close():
    with lock:
        now, opened = time.time(), state["opened"]
        state.update(since=open_since(now), opened=None, closed=now)
        if opened is None:
            state["orphan_close"] = now
            log(event="close_unmatched")
            return "was not open"
        log(event="close", minutes=round((now - opened) / 60, 1), calls=state["calls"])
        return "closed"


def do_pass(minutes):
    with lock:
        state["pass_until"] = time.time() + minutes * 60 if minutes > 0 else 0.0
    log(event="pass", minutes=minutes)
    return f"pass for {minutes} min" if minutes > 0 else "pass cancelled"


def do_testmode(on):
    with lock:
        state["test_until"] = time.time() + TEST_TTL if on else 0.0
        new_sitting()     # so test and real sessions never mix
        state.update(opened=None, closed=0.0, last_buzz=0.0)
    log(event="testmode", on=on, test=on)
    return "test mode on" if on else "test mode off"


def status():
    now = time.time()
    o, p, t = state["opened"], state["pass_until"], state["test_until"]
    return json.dumps({"open_minutes": round((now - o) / 60, 1) if o else None, "calls": state["calls"],
                       "proven_minutes": round(state["used"] / 60, 1), "since_alert_minutes": round(open_since(now) / 60, 1),
                       "call_in_s": round(state["due"] - open_since(now)) if state["due"] is not None else None,
                       "paused": os.path.exists(PAUSED),
                       "pass_minutes_left": round((p - now) / 60, 1) if p > now else 0,
                       "test_minutes_left": round((t - now) / 60, 1) if t > now else 0,
                       "timer_min": CALL_AFTER / 60, "now": round(now, 1)})


class H(BaseHTTPRequestHandler):
    def reply(self, body, ctype="text/plain; charset=utf-8"):
        b = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def handle_any(self):
        u = urlparse(self.path)
        parts = u.path.strip("/").split("/")
        if len(parts) != 2 or not hmac.compare_digest(parts[0].encode(), TOKEN.encode()):
            self.send_response(404); self.end_headers(); return
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        a = parts[1]
        if a == "open":
            self.reply(do_open())
        elif a == "close":
            self.reply(do_close())
        elif a == "buzz":
            self.reply(do_buzz())
        elif a == "pass":
            try:
                self.reply(do_pass(max(0, min(600, int(q.get("min", "45"))))))
            except ValueError:
                self.reply("bad min")
        elif a == "status":
            self.reply(status(), "application/json")
        elif a == "events":
            n = max(1, min(300, int(q.get("n", "60")) if q.get("n", "60").isdigit() else 60))
            self.reply(json.dumps(list(recent)[-n:]), "application/json")
        elif a == "testmode":
            self.reply(do_testmode(q.get("on", "1") == "1"))
        else:
            self.send_response(404); self.end_headers()

    do_GET = do_POST = handle_any

    def log_message(self, *a):
        pass   # never log paths: they carry the token


if __name__ == "__main__":
    load_recent()
    threading.Thread(target=ticker, daemon=True).start()
    ThreadingHTTPServer((os.environ.get("BIND", "127.0.0.1"), int(os.environ.get("PORT", "8103"))), H).serve_forever()
