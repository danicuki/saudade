# Saudade for iPhone

A native app that shows the map kept by your own computer. The app stores no names and no messages:
each answer comes, encrypted, straight from your computer, and is gone when the app closes. What it
does and why is in [`docs/IPHONE.md`](../docs/IPHONE.md).

It needs iOS 17 or newer, and Saudade running on your computer.

## What is ready

Pairing, Home, People, a person's page, Ask, Messages (the conversations
of every channel, with search, filters and voice messages) and, in More: What's new (what came since
the last visit), Rewind (your life in people, year by year), Review (the questions only you can answer,
one at a time, with how two people are related), Circles, both maps, Companies, Ties, Lists, Campaigns,
Sources (the archives, and bringing everything worked out from them up to date) and Preferences.

Not here yet, and on the web page: on a person's page, adding an address, saying that one works or not,
"this is me", joining or separating two people and writing the story again; the comments on the screens
and the page that counts how often the answers were right; the list of email addresses of a circle,
writing the names of the topics again, and the graph of how people are related.

Four things stay on the computer: bringing new archives in, downloading the model that hears voice
messages, the demonstration mode, and the list of connected phones.

A message of a campaign opens in its own app, with the words already in it where that app lets them
in; the others get them by copy and paste. You send it yourself, and on the way back the app asks
whether you did.

A question is answered by your computer, so you can leave the app while it works: coming back, the
app asks for the answer. iOS lets no app wait in the background for minutes, so the phone does not
ring when a long research ends. The phone keeps only the number of each work; the questions and the
answers are asked from the computer again.

Voice messages show their words when the computer wrote them down. Their sound plays too: WhatsApp and
Telegram keep it as Opus in an Ogg file, which the app puts in the kind of file iPhones open, in
memory. A sound in a format iOS does not know says so.

## Install it on your iPhone

Apple lets anybody put their own build of an app on their own iPhone. You need a Mac with Xcode 16 or
newer and an Apple Account; the paid developer program is not necessary.

1. Open `ios/Saudade.xcodeproj` in Xcode.
2. In **Xcode > Settings > Accounts**, add your Apple Account. It gets a free team called
   *Personal Team*.
3. Make a file `ios/Config/Local.xcconfig` with your team and a name of your own for the app. Git
   ignores this file, so your account never goes into the repository:

   ```
   DEVELOPMENT_TEAM = ABCDE12345
   SAUDADE_BUNDLE_ID = com.example.yourname.saudade
   ```

   The ten characters of the team are in **Keychain Access**: open your *Apple Development*
   certificate and read *Organizational Unit*. (You can also pick the team in **Signing &
   Capabilities**, but Xcode then writes it into the project file: do not commit that change.)
4. Connect the iPhone by cable and trust the computer. On the iPhone, turn on **Settings > Privacy &
   Security > Developer Mode**; it restarts.
5. Choose your iPhone at the top of the Xcode window and press **Run**.
6. The first time, iOS asks you to trust yourself: **Settings > General > VPN & Device Management**,
   your account, **Trust**.

With a free account the app opens for **7 days**. After that, connect the iPhone and press Run again:
the pairing is kept. With the paid program it lasts a year.

## Pair it with your computer

1. On the computer, open Saudade and go to **Preferences > iPhone**. Turn it on and choose **Add an
   iPhone**. A code appears; it is good for ten minutes and for one phone.
2. In the app, tap **Scan the code**. (Or copy the link on the computer and paste it in the app.)
3. iOS asks whether Saudade may find devices on your local network. Allow it: that is how the app
   reaches the computer. If you said no, change it in **Settings > Privacy & Security > Local
   Network**.

Away from home the app needs a private network that joins the phone and the computer, such as
[Tailscale](https://tailscale.com) or WireGuard, working on both. Turn it on before pairing and the
code already carries both addresses; the app then uses whichever answers.

If you lose the phone, remove it in **Preferences > iPhone** on the computer: its next question is
refused.

## Look at it without a computer

**See it with examples** on the first screen shows invented people, with no network at all. In Xcode,
the launch argument `-demo` (in the scheme, turned off) does the same.

## Work on it

| Folder | What is in it |
|---|---|
| `SaudadeCore/` | everything without a look: pairing, connection, answers, the state of each screen. A Swift package that also builds on Linux |
| `App/` | the screens, in SwiftUI, and the texts in both languages |
| `AppTests/`, `UITests/` | the tests inside the app, and the tour that takes a picture of every screen |
| `Contract/` | real answers of the server over the demo base, cut to what the app reads |
| `ci/` | what the workflow needs: a stand-in for the computer, and the pictures' names |

```
swift test --package-path ios/SaudadeCore                        # the core, on a Mac or on Linux
uv run --no-sync pytest -q tests/test_phone_contract.py tests/test_ios_strings.py tests/test_ios_project.py
```

- **The app reads a new field?** Add it to the model, run `SAVE_READS=1 swift test --package-path
  ios/SaudadeCore`, then `uv run --no-sync python tools/ios_fixtures.py`. The Python test then guards
  that field on the server's side.
- **A new sentence?** Write it in English in the code and add its Portuguese to
  `App/Localizable.xcstrings`.
- Without a Mac, push the branch: the workflow **iPhone app** builds it, runs every test and keeps the
  pictures of the screens as `iphone-screens`.

There are no packages of other people, no analytics and no crash service, and none may be added.
