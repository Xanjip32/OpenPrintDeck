# <img src="../assets/openprintdeck-icon.svg" alt="OpenPrintDeck" width="36" height="36" align="absmiddle"> Remote access

OpenPrintDeck has **no custom VPN and opens no ports**. Every listener binds to `127.0.0.1`.
[Tailscale](https://tailscale.com) is the supported way in from outside, and it is optional.

## The three pieces

```
 phone / laptop  ──Tailscale (WireGuard)──►  printer-room PC running OpenPrintDeck  ──LAN──►  printers
   (anywhere)          HTTPS *.ts.net             127.0.0.1:8080 dashboard                (never exposed)
                                                  127.0.0.1:8079 Setup (never published)
```

| Where you are | How you reach the dashboard | Printers |
|---|---|---|
| On the printer-room PC | `http://127.0.0.1:8080/` (dashboard), `http://127.0.0.1:8079/setup` | reached directly by the PC |
| Anywhere, with Tailscale | `https://<pc>.<tailnet>.ts.net/` published by `tailscale serve` (Setup → Publish) | reached **through** the PC; printers never get a public or tailnet address |
| Without Tailscale | not reachable (by design) | – |

Printers only ever talk to the OpenPrintDeck PC on the local network. Do **not** port-forward printer
ports (80, 7125, 8883, 990, 6000) or OpenPrintDeck itself, and never use Tailscale Funnel.

## Who may do what

1. **Tailscale identity** (default `auth.mode: tailscale`): `tailscale serve` adds the signed-in
   account; `allowed_users` restricts who gets in, `read_only_users` may watch but not upload or
   control.
2. **Sign in with Tailscale** (`auth.tailscale_sso: true`, `password` mode only): the sign-in page
   offers a button instead of a user name and password. Reached through Tailscale the account is
   already known, so it is one click. On the PC itself there is no such account, so Tailscale is
   asked to log in, the person picks their account on tailscale.com, and the account Tailscale
   reports is used; that path answers requests from `127.0.0.1` only, so a remote visitor can
   never start a login on the PC. `allowed_users` still decides who gets in, and every attempt is
   in `audit.log` with `method: tailscale`.
   It is deliberately **not** offered in `tailscale+password`: there the Tailscale account is
   already the first of two checks, so letting it stand in for the password would leave one check.
3. **Password login** (`auth.mode: password` or `tailscale+password`): dashboard accounts created
   with `py run.py --add-user NAME --role admin|operator|viewer`. Passwords are PBKDF2-SHA256
   hashed (310 000 iterations), sessions are HttpOnly + SameSite=Strict cookies (Secure on
   `*.ts.net`), at most 5 login attempts per 15 minutes per source and account, and 20 per account in total, then
   a wait of up to 15 minutes.
   `tailscale+password` requires both an allowed Tailscale account **and** a password.
4. **Setup page** (8079) is only for the PC itself and is never published.
5. Changing printers remotely needs an account in *Allowed Tailscale accounts*. Dangerous actions
   (cancel, start) need an explicit confirmation; every control, upload and config change is in
   `audit.log`.

## What happens when something is down

| Outage | Effect |
|---|---|
| Internet down | Dashboard on the PC keeps working; remote access and phone notifications stop until it is back. Printers keep printing. |
| Tailscale down / logged out | Remote access stops. Local dashboard and printers unaffected. |
| OpenPrintDeck PC off or app stopped | No dashboard, no notifications, no queue. **Printers keep printing**: OpenPrintDeck never streams G-code to a printer (files are uploaded to the printer first, and Marlin serial is monitor-only). |
| One printer offline | Only its tile goes offline; the monitor backs off on it (up to 60 s) and keeps polling the others concurrently. A *reconnected* notification comes when it is back. |
| Printer firmware refuses a command (Bambu authorization) | The refusal is shown; nothing is retried in a loop. |

## One machine runs it

OpenPrintDeck runs on the PC the printers are reachable from, and every other device opens its
Tailscale link. There is nothing to install on your phone or your laptop: the dashboard they get
is the real one, with live cameras, Mainsail, the queue and file uploads.

Printers are always reached from the machine on their own network. OpenPrintDeck never puts a
printer on the tailnet or in the cloud: that would mean exposing printers or building a VPN, which
this project avoids.

Never use Tailscale Funnel for any of this. Funnel publishes to the open internet and adds no
account header, so every check above disappears.
