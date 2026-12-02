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
| A watched server is off or logged out (client mode) | Its printers show the server's own reason instead of a status, and the client asks less often (up to once a minute). The client's own printers are unaffected. |
| OpenPrintDeck PC off or app stopped | No dashboard, no notifications, no queue. **Printers keep printing**: OpenPrintDeck never streams G-code to a printer (files are uploaded to the printer first, and Marlin serial is monitor-only). |
| One printer offline | Only its tile goes offline; the monitor backs off on it (up to 60 s) and keeps polling the others concurrently. A *reconnected* notification comes when it is back. |
| Printer firmware refuses a command (Bambu authorization) | The refusal is shown; nothing is retried in a loop. |

## Server and client machines

Printers are always reached from the machine on their own network. OpenPrintDeck never puts a
printer on the tailnet or in the cloud: that would mean exposing printers or building a VPN, which
this project avoids. What a second machine can do is **watch** the first one.

```
 shop PC (Server)  ──LAN──►  printers          office PC (Client)
   publishes itself                              its own printers (LAN)
   with `tailscale serve`  ◄──Tailscale──        + the shop PC's printers, read-only
```

Set it in **Setup > This machine**:

| Role | What the machine does |
|---|---|
| **Server** (default) | Runs the printers wired to it. Publish it to watch it from a phone, a laptop or a client. |
| **Client** | Keeps its own printers **and** shows a server's printers read-only: status, job, progress and camera picture. No start, pause, cancel or send. |

### How the two machines trust each other

Nothing is stored on the client to prove who it is, and there is no token to copy or rotate.

1. **The connection** can only be made from inside your tailnet (WireGuard). A machine that is not
   in the tailnet cannot open it at all.
2. **The client is identified** by `tailscale serve` on the server, which stamps every request with
   the Tailscale account of the machine that sent it. The client cannot forge that header: it is
   added by the server's own Tailscale daemon. The server then checks the account against its
   `allowed_users`. In a one-person setup that list holds your own account, which is what makes
   "the same account on both machines" work. To let someone else watch, add their account; there is
   no rule that the accounts must match.
3. **The server is identified** by its HTTPS certificate for `<machine>.<tailnet>.ts.net`, which
   only your tailnet can obtain for that name. Certificates are verified against the system trust
   store, and a certificate error is reported rather than worked around.
4. **The client can only read.** It sends GET requests only, and a control or upload call for a
   watched printer is refused on the client as an unknown printer. An allowed account on the
   server can still do those things from the server's own dashboard.

When the server refuses or cannot be reached, the client shows the server's own words (for example
that this machine's account is not on its allowed list) so there is something to act on.

Two cases where this does not work, and what to do:

* **The client is a tagged device** (`tailscale up --advertise-tags=...`). A tagged node has no
  user account, so `tailscale serve` sends no account and the server refuses it when
  `require_tailscale_identity` is `true` (the default). Sign that machine in as a user, or use an
  API token from the server's Setup page for programs that need one.
* **The server asks for a password** (`auth.mode: password` or `tailscale+password`). A client has
  no password to give, so keep the watched server on Tailscale identity.

Never use Tailscale Funnel for any of this. Funnel publishes to the open internet and adds no
account header, so every check above disappears.
