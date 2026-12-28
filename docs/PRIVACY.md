# Privacy policy

Saudade is software you run yourself. There is no Saudade service, company, or server that
receives your data. This page describes what the software does with your information, and it is
the privacy policy you can link to when you create your own Google OAuth client for the Gmail
relay.

## What Saudade reads

Saudade reads only the archives and apps you point it to: email exports, messaging apps,
social network exports, and, if you sign in with Google, your Gmail messages through the
read-only `gmail.readonly` permission. It never sends, changes, or deletes email.

## Where your data goes

- Everything is stored and processed on your own computer, or on a server you control.
- Nothing is sent to the authors of Saudade or to any third party.
- AI features run on your own Ollama: on this computer by default (`127.0.0.1:11434`), or on
  another machine of yours on a private network (such as your local network or Tailscale) only
  after you explicitly accept it on screen, with each step logged beforehand in `outbound_log`.
  Cloud models (`:cloud`) and public internet addresses are always refused.
- Online lookups (DNS, Gravatar, GitHub, personal websites) are off by default. You can turn
  them on provider by provider, and every request is logged before it goes out.

## Google user data

When you connect Gmail with your own Google OAuth client:

- Saudade asks only for read-only access (`https://www.googleapis.com/auth/gmail.readonly`).
- The sign-in token stays on your personal computer, in the system keychain. It is never sent to
  the server or anywhere else.
- New messages are copied only to your own server or computer, where they are added to your
  local database. They are not shared, sold, or used for advertising.
- Saudade's use of information received from Google APIs follows the
  [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
  including the Limited Use requirements.
- You can disconnect at any time with `mac_relay.py gmail-logout <address>`, or by removing
  access at <https://myaccount.google.com/permissions>. Deleting the `data/` folder removes
  everything Saudade stored.

## Contact

Questions about this policy: open an issue in the project's GitHub repository.
