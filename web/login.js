'use strict';
// Sign-in page. Two ways in, both ending in an HttpOnly session cookie:
//   * user name and password (auth mode "password" or "tailscale+password")
//   * Sign in with Tailscale, when the printer PC has it turned on. Through Tailscale the account
//     is already known, so it is one click. On the PC itself, Tailscale is asked to log in and the
//     person picks their account (Google, GitHub, Microsoft...) on tailscale.com; this page then
//     waits for Tailscale to come up and signs in with the account it reports.
const $ = id => document.getElementById(id);
const WAIT_MS = 3000;           // how often to look while Tailscale is being logged in
const GIVE_UP_MS = 180000;

async function post(path) {
  const r = await fetch(path, { method: 'POST', headers: { 'X-Dashboard': '1', 'Content-Type': 'application/json' }, body: '{}' });
  return { ok: r.ok, data: await r.json().catch(() => ({})) };
}

function say(text, kind) {
  const msg = $('ts-msg');
  msg.textContent = text;
  msg.className = 'msg' + (kind ? ' ' + kind : '');
}

$('login-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const err = $('login-error');
  err.textContent = '';
  try {
    const r = await fetch('/api/login', {
      method: 'POST',
      headers: { 'X-Dashboard': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: $('user').value, password: $('password').value }),
    });
    if (r.ok) { location.href = '/'; return; }
    err.textContent = (await r.json()).error || 'Sign in failed';
  } catch (e) {
    err.textContent = 'OpenPrintDeck is not answering';
  }
});

const tsButton = $('ts-login');
let deadline = 0;

async function signInWithTailscale(first) {
  if (first) deadline = Date.now() + GIVE_UP_MS;
  let answer;
  try {
    answer = await post('/api/login/tailscale');
  } catch (e) {
    say('OpenPrintDeck is not answering', 'bad');
    tsButton.disabled = false;
    return;
  }
  const { ok, data } = answer;
  if (ok && data.ok) { location.href = '/'; return; }
  if (ok && data.waiting) {
    if (data.auth_url && first) {
      window.open(data.auth_url, '_blank', 'noopener');
      const link = document.createElement('a');
      link.href = data.auth_url;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = 'Open the Tailscale sign-in page';
      say('');
      $('ts-msg').append('Pick your account in the new tab, then come back. ', link);
    } else if (first) {
      say('Waiting for Tailscale…');
    }
    if (Date.now() < deadline) { setTimeout(() => signInWithTailscale(false), WAIT_MS); return; }
    say('Tailscale did not finish signing in. Try again.', 'bad');
    tsButton.disabled = false;
    return;
  }
  say(data.error || 'Could not sign in with Tailscale', 'bad');
  tsButton.disabled = false;
}

tsButton.addEventListener('click', () => {
  tsButton.disabled = true;
  say('Checking Tailscale…');
  signInWithTailscale(true);
});

(async function showOptions() {
  try {
    const r = await fetch('/api/login/options');
    if (!r.ok) return;
    const options = await r.json();
    $('sso').hidden = !options.tailscale;
  } catch (e) { /* the password form still works */ }
})();
