# iPhone app

A native iPhone app for Saudade. Only the interface lives on the phone: every answer comes, over
an encrypted connection, from the person's own computer, which keeps the archive, the models and
all the work. It is not the web page in a frame: it is written in SwiftUI, with the gestures,
lists, search, sheets and system settings an iPhone user expects.

Nothing goes through a server of anybody else. The phone reaches the computer directly, on the
home network or through a private network of the person's own (Tailscale, WireGuard, a VPN).

## Principles

1. **Off until asked for.** The computer accepts no phone until the person turns on **Preferences >
   iPhone**. Turning it off closes the door at once, for every phone.
2. **Encrypted and recognised, without an authority.** The computer makes its own certificate. The
   phone learns its fingerprint from the QR code and refuses any other, so nobody on the same Wi-Fi
   can read or pretend.
3. **One key per phone.** Each phone gets its own token when it pairs. The list of phones shows when
   each one was last used and has a **Remove** button; removing takes effect on the next request.
4. **The phone keeps no archive.** Answers live in memory and are gone when the app closes. Only the
   token, the fingerprint and the addresses are kept, in the Keychain, for this device only and never
   in a backup. The app asks for Face ID (or the passcode) to open, and covers its screen in the app
   switcher.
5. **No third parties.** No packages, no analytics, no crash service, no Apple Maps (asking Apple for
   map tiles tells it where the people live): the map draws the outline the computer sends.
6. **Same rules, one place.** The phone calculates nothing about people. Scores, roles, filters and
   texts come from the API, already in the person's language.

## Connection

The computer opens a second listener, apart from the web page's own (which stays on 127.0.0.1):

| | |
|---|---|
| Protocol | HTTPS only (TLS 1.2 or newer), HTTP/1.1 with keep-alive, JSON compressed with gzip |
| Port | 8768 (`phone_port`) |
| Accepts | private addresses only: home networks, link-local, `100.64.0.0/10` (Tailscale), private IPv6 |
| Certificate | EC P-256, made on the computer, kept beside the database, readable by its owner only |
| Fingerprint | SHA-256 of the certificate in DER form, base64url without padding (43 characters) |

### Pairing

**Preferences > iPhone > Add an iPhone** shows a QR code that holds one link, good for ten minutes and
for one phone:

```
saudade://pair?v=1&a=192.168.1.20:8768,100.64.0.5:8768&f=<fingerprint>&c=<code>
```

`a` has one or more `host:port`, separated by commas, in the order to try. The app connects to all of
them at the same time, keeps the first that shows the right certificate, and sends:

```
POST /api/phone/pair      (no token)
{"v": 1, "code": "<code>", "name": "My iPhone", "model": "iPhone16,1"}

200 {"token": "<token>", "device": {"id": "…", "name": "My iPhone"}, "server": {…as in hello…}}
403 {"code": "pair", "error": "…"}      the code is wrong, used or too old
```

### Every other request

```
Authorization: Bearer <token>
X-Contacts-Lang: en | pt                (the app's language; optional)
```

- The routes, queries, bodies and answers are the ones of the web page (`src/contacts/web/`), so every
  screen of the site can be reached. A POST carries `Content-Type: application/json`; no `Origin` and no
  cookie.
- Errors: `{"error": "<text to show>", "code": "<code>"}`. Code `key` (401) means this phone was
  removed: forget the token and show the pairing screen. Code `busy` (503): try again shortly.
- Not for a phone (403, code `phone`): `/api/desktop/…` and the management of phones itself.

```
GET /api/phone/hello
200 {"api": 1, "version": "0.2.0", "name": "<the computer>", "lang": "en",
     "demo": false, "addresses": ["192.168.1.20:8768", "100.64.0.5:8768"]}

POST /api/phone/leave {}                this phone gives its own token back
```

`api` goes up only when an answer changes in a way an older app cannot read. The app replaces its
list of addresses with the one in `hello`, so a new home address is learnt while the other still works.

## Screens

Five tabs, as an iPhone app has, and the rest one tap away in **More**:

| Tab | What it shows | Web screens |
|---|---|---|
| Home | what deserves attention today: people to write to, this day in other years, what waits for a decision | Home, Rewind (today) |
| People | the list with search, filters and sort; a person's page: history, story, closeness over time, dated facts, ties, sources, actions | People, Profile, Life facts |
| Ask | a question, its answer with the messages that prove it, right or wrong, research in depth | Ask |
| Messages | conversations by person and channel, search in everything, voice messages with their text | Messages |
| More | Review, Circles, Map, Places, Companies, Lists, Campaigns, Ties, Rewind, What's new, Sources, Preferences | the same |

## Code

- `ios/`: the Xcode project, the app and its tests. `docs/IPHONE.md` (this file) is the contract.
- `src/contacts/phone.py` and `src/contacts/web/phone_api.py`: the listener, the pairing and the list
  of phones.
- `ios/Contract/`: for each route the app uses, the fields it reads. A Python test checks them against
  the real server over the demo base, and the Swift tests decode the same answers, so a change on
  either side that breaks the other fails a test.

Installing it on a phone is explained in `ios/README.md`.
