Saudade as a desktop app: download, install, and bring your own archives in from the screen. No terminal.

**New in 0.1.3**

- **Look first, with example data.** The welcome screen and Preferences have a button that opens Saudade on an invented archive: people, conversations, circles and stories, in a folder of its own. A mark on every screen says so, nothing of yours is read or changed, and one click brings you back.
- **Instagram.** Bring the file Instagram lets you download (JSON or HTML): conversations, followers and following, close friends, blocked accounts. A download that only has photos and videos is told apart, with a plain message about what to ask Instagram for.
- **Your e-mail addresses, in one list.** Preferences → You shows every address Saudade takes as yours (typed by you, found in your sent mail or by your name), with a field to add more, several at once, and "It's mine" / "Not mine" on each.
- **Two fixes from testing:** a comment is saved once (a late click could save it twice), and the list of people merged automatically no longer shows the answer of an earlier click.

**New in 0.1.2**

- **Your own Ollama on another machine.** If your computer points Ollama at another machine of yours on a private network (home network, Tailscale), the local AI card shows it and asks before using it; you can also type the address. Public internet addresses and `:cloud` models are always refused, and each step is logged before any content leaves this computer.
- **Download the models with a button**, with progress on the screen. No terminal.
- **Comments stay with you.** The Comment form now says so: the note is kept on this computer and sent to nobody. Review > Quality lists your comments, to read again, copy, mark as resolved and erase.

**New in 0.1.1**

- **WhatsApp is in the welcome guide.** Bring conversations exported from the phone (iPhone and Android, one file per conversation), or, on a Mac, read the WhatsApp installed on that Mac with one click.
- **Several of your own e-mail addresses.** The build step takes all of them at once, and the last step has a field for one more.
- **An honest local AI card.** It says where it looked for Ollama and what answered, lists the models the computer already has, and gives the steps for macOS, Windows and Linux.
- **Ask builds its search index with a button**, with its progress on the screen.
- **See where your data is, and start over.** Preferences ends with "Your data on this computer": the folder, a button that opens it, and "Erase everything and start over". Removing the app never removed its data; now there is a button for that.

**This is a preview.** The installers are not signed with a paid developer certificate yet, so each system asks once before opening the app:

- **macOS** — open the `.dmg`, drag **Saudade** onto **Applications**, and start it. macOS says it cannot verify the app. Open **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** beside "Saudade". From then on it opens like any other app.
  - `Saudade-…-macos-arm64.dmg`: Macs with Apple silicon (M1 and later).
  - `Saudade-…-macos-x64.dmg`: Macs with an Intel processor.
- **Windows 10 and 11** — run `Saudade-…-windows-x64-setup.exe`. If "Windows protected your PC" appears, click **More info** and then **Run anyway**. It installs for your user only, without administrator rights.

Everything stays on your computer: the app listens on `127.0.0.1` only and sends nothing anywhere. Step-by-step instructions, where your data is kept, and how to remove it: [docs/INSTALL.md]({REPO}/blob/main/docs/INSTALL.md).

`SHA256SUMS.txt` lists the checksum of each file.
