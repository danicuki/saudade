Saudade as a desktop app: download, install, and bring your own archives in from the screen. No terminal.

**New in 0.1.10**

- **Saudade is faster, most of all when you open it.** The first pages after a restart used to wait for the disk; on a large archive they now open in a quarter of the time, and going back to a page you have already seen is immediate until something changes.
- **Updates take less time.** A source whose files did not change is not read again, each e-mail is read once and not at every step, and several steps take about half the time. The results are the same.
- **Your answers and your typing stay.** An answer given in Review during a long search is kept, the list you are typing in no longer jumps, and a screen you have left says nothing more.
- **Fixes in imports:** accents and the date of first contact in some address-book files, emojis and curly quotes in Facebook and Instagram exports, and mails with half an emoji, which used to stop the import. A file that failed to import stays waiting instead of being marked as done, and a first build you stop really stops.
- **The world map in Places fits its frame.** The far north and the far south were stretched and cut off.
- **Preferences survive a typing mistake** in the settings file, and a file saved by Notepad on Windows is read as it should.

**New in 0.1.9**

- **A fix for 0.1.8:** an update, or Ask's search index, could stay busy for hours without an error when the local model left a note unfinished. If an update of yours has been running for very long, close Saudade, install this version, and start the update again: nothing that was read is lost.

**New in 0.1.8**

- **Ask finds people by what their messages say.** "Who has done a silent retreat?" now gives the people, each with the line that shows it, checked one by one by the local model. Period, channel, place and role in the question hold for the messages too, and people who only mentioned the subject are listed apart.
- **Research in depth.** Under an answer there is a button that searches the same question in many ways, for a few minutes, and joins what it finds. Every sentence points at its messages, you see the searches it made, you can stop it and keep what it has, and you can open other pages while it works.
- **Whole years and whole relationships.** "What was 2009 like?" and "how did my friendship with Ana change?" are told from dated notes the local model takes from your conversations, and each note points at the messages behind it. The notes are read a little at each update, closest people first.
- **A life line on each profile.** Jobs, studies, homes, trips and family events, with dates and the messages that show them. Mark one right or wrong, correct it, or add your own. "When did Ana change jobs?" is answered from it at once.
- **Say whether an answer is right.** Each answer has right and wrong buttons, and a place to write what it should have said. Your marked questions are kept on this computer, and can be asked again later to see whether Ask got better.
- **Ask finds more, and says less often that it found nothing.** A name in a question now guides the search instead of closing it, so what others told about someone is found too. Search by meaning uses a model that reads many languages, and is turned on with a button.
- **Closeness looks at who answers.** Conversation in both directions counts for more than messages in one direction, and one very long message no longer weighs as much as many days of talk. Preferences has a setting for each part of the rule.
- **Voice messages count everywhere.** Stories, roles, topics and closeness read the text of transcribed voice messages.
- **Fixes:** an update that finds the database in use tries again instead of stopping, and the questions about each person's roles take a third less time.

**New in 0.1.7**

- **Voice messages become text you can search.** Sources has a voice card: one button transcribes the audio of your voice messages on this computer, with progress and a stop button, and it picks up where it left off. The text shows under each voice message, is found by the search in Messages, and Ask reads it too. Nothing is sent anywhere: the transcription engine now comes inside the app, and it runs on the processor, so a large archive takes hours.
- **Choose and download a transcription model from the screen.** Four sizes, from about 75 MB to about 1.6 GB, with a recommendation for your computer. The download starts only after you click, is anonymous, is written in the log of what leaves the machine, and goes to the standard model cache so other programs can share the file. Preferences lets you choose which model to use and whether new voice messages are transcribed at every update (off unless you turn it on, and limited to ten minutes per update).
- **Rename anyone.** A pencil beside the name on a person's or a company's page lets you call them what you want: fix a typo, complete a name. The name is yours to keep through every rebuild, "back to the original" undoes it, and the person is still found by the name the sources give.
- **Voice messages from a second computer.** The Mac relay can bring the audio of WhatsApp and Signal voice messages (off until you turn it on with `voice on`), so they can be played and transcribed on the machine that holds your archive.
- **A fix for the Mac relay:** WhatsApp's conversations are copied even when WhatsApp left its database closed.
- The installers are larger (about 135 to 160 MB) because they now carry the transcription engine.

**New in 0.1.6**

- **Where someone lives and their gender, at the top of the profile.** Both now show in the first lines of a profile, with what your archive says (or that nothing is known) and a button each to say it or correct it yourself. The side panel of People shows the same, so you can go down the list of the people close to you and fill them in.
- **Find your voice messages.** Messages has a Voice filter: "Voice only" keeps the conversations that have voice messages and walks through them one by one, and "With audio" keeps the ones you can play here. On Sources, each source's count of voice messages leads to it.
- **Signal from a second computer: photos, files and voice messages arrive as what they are.** Recent versions of Signal Desktop keep attachments where the relay did not look, so those messages showed as "other item". With the relay updated (`python3 relay/mac_relay.py update` on the Mac), the messages already here are corrected in place and nothing comes in twice.
- **A fix:** in the side panel of People, Escape closes the editor that is open, not the panel.

**New in 0.1.5**

- **Where your people are, on a map.** A new Places page shows the people of your archive on a world map, by country and city. It is worked out on your computer from phone numbers, address-book cards and the profiles you already have: no network request is made. People has a country and city filter, and each profile says where the person lives (as "likely" when the evidence is thin), where that came from, and lets you correct it by hand.
- **Voice messages, as what they are.** A voice message is now its own kind of message, with its length, in WhatsApp, Telegram, Facebook Messenger, Instagram and Signal archives. When the archive holds the audio file, Messages plays it, and Sources says for each source how many voice messages there are and how many came with audio. On a Mac, "WhatsApp on this Mac" now looks at the app only after your click and asks, with the count and the size, whether to bring the audio too.
- **No screen sends you to a terminal.** Every notice and error that used to name a command now has a button or plain words, and Ask works right after the first build.
- **A safer disguised demonstration.** Its final check also catches a name next to any sign, and it no longer starts over because of plain numbers that match by chance.
- **Two fixes:** a WhatsApp chat present in three copies (the app and two exports) is kept once, and a damaged audio file inside an archive no longer stops the import.

**New in 0.1.4**

- **A demonstration made from your own archive.** Preferences can now build "my data disguised": the same shape as your archive (how many people, how much contact in each year, the roles and circles) with every name, address, phone number, company and text made up. Before it opens, a final check looks through every generated file for anything of yours and throws the result away on a single find. Your own data is only read, never changed.
- **The People list opens with the people you know.** It shows who exchanged direct messages with you, in either direction, and anyone you marked by hand. Everyone else (only in groups, in mailing lists, or in the address book and social networks) stays stored: one click away, and always in search. A preference brings the full list back.
- **Woman or man, as a likely fact.** Each person gets a likely gender from the name and from how the conversations address them, shown on the profile with where it came from and a button to correct it. People has a filter for it, and a preference turns it off.
- **Messages with one person show that person.** With a person chosen in Messages, an open e-mail conversation shows only the messages with that person, says how many are with other people, and shows those on one click.
- **A language from little text.** One or two days of conversation are now enough to find a person by language, shown as "likely" when the evidence is thin.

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
