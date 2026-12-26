# TikTok nudge

**Your phone rings after ten minutes of TikTok.** You answer, and a voice asks whether this is a real break or time to put it down. If you keep scrolling, it calls once more five minutes later.

I made it because blocking didn't suit me. Sometimes I want to waste time: while eating, or as a passenger in a car. A call is hard to ignore and easy to say yes to, and a **pass** switches it off for a while.

## How it knows

Ten minutes *of what* turned out to be the hard part. An iPhone can tell your server when TikTok opens and closes, but it says nothing when you lock the phone with TikTok on screen. My first version was a simple timer, and it called when I had already put the phone down.

So it combines two signals, and each covers the other's blind spot:

| Signal | Good at | Bad at |
|---|---|---|
| **Opened / closed** (Shortcuts) | Exact times | Keeps counting while the phone is locked |
| **Buzzkill** (a free app that notifies after every 5 minutes of real use) | Never counts a locked phone | Comes up to 2.5 minutes late, and some alerts never arrive |

Opened and closed measure the minutes. Each Buzzkill alert proves those minutes were real. The full rules are at the top of [`tiktok_nudge.py`](tiktok_nudge.py).

**It is not exact.** In a replay of six days of my own use, with simulated alerts, about two thirds of first calls came within two minutes of the ten-minute mark, and about 7% came while TikTok wasn't in use. Lost alerts cause most of the misses.

## What you need

- An iPhone with Shortcuts and [Buzzkill](https://apps.apple.com/app/id6754295660), the one by Jens Somers. The steps below were done on iOS 27.
- A Linux server with Python 3. There is nothing to install with pip.
- An HTTPS address for it, through a reverse proxy, so it works away from home too.
- Something that can place a call. I use [phone-ai-gateway](https://github.com/AlaaLabban/phone-ai-gateway) and its `call-me.sh`. Any command that takes the message as its last argument works.

## Install

```bash
sudo git clone https://github.com/AlaaLabban/tiktok-nudge.git /opt/tiktok-nudge
sudo cp /opt/tiktok-nudge/nudge.env.example /etc/tiktok-nudge.env
sudo chmod 600 /etc/tiktok-nudge.env            # then fill it in
sudo cp /opt/tiktok-nudge/tiktok-nudge.service /etc/systemd/system/     # set User=
sudo systemctl enable --now tiktok-nudge
```

Point your reverse proxy at `127.0.0.1:8103`. **The secret token is part of every address, so your proxy's access log will contain it.** Turn that log off for this site, or keep it private.

With phone-ai-gateway, these two settings ring only the iPhone app, once, with no retries. Add them to `/etc/tiktok-nudge.env`:

```
CALL_PHONES=app
CALL_RETRIES=0
```

## Set up the iPhone

1. **Buzzkill:** choose TikTok only, every 5 minutes, and start it. If you don't want to see its alerts, allow its notifications in Notification Center only. Don't turn them off completely, because the next step needs them.
2. **Four shortcuts**, each with one action, *Get Contents of URL*:

| Shortcut | Runs | Address |
|---|---|---|
| Nudge open | when TikTok is opened | `https://<your address>/<token>/open` |
| Nudge close | when TikTok is closed | `https://<your address>/<token>/close` |
| Nudge buzz | when a notification from Buzzkill arrives | `https://<your address>/<token>/buzz` |
| TikTok pass | when you tap it | `https://<your address>/<token>/pass?min=45` |

3. **Run each one once by hand** and allow it to connect. An automatic run can't answer that question, so it would fail silently.
4. Turn off "Notify When Run", and let the buzz one run while the phone is locked.

Try it with `/<token>/testmode?on=1`: alerts count at once and no call is placed. `/<token>/events` shows what arrived.

## Pausing it

- For a while: the pass shortcut. `pass?min=0` cancels it.
- Until you say so: `sudo touch /var/lib/tiktok-nudge/PAUSED`. Delete the file to resume.

## Good to know

- Buzzkill sends nothing during Do Not Disturb, a Focus or Sleep, so there are no calls then.
- If you lock the phone while a call is already waiting, it can still ring.
- If the server is down, nothing happens and nothing tells you.
- Every open, close, alert and call is saved in `sessions.jsonl` on your own server, and nowhere else.

## Tests

```bash
python3 -m unittest discover tests
```

They run the rules against a simulated clock and place no calls.

## License

MIT
