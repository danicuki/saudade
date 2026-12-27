Saudade as a desktop app: download, install, and bring your own archives in from the screen. No terminal.

**This is a preview.** The installers are not signed with a paid developer certificate yet, so each system asks once before opening the app:

- **macOS** — open the `.dmg`, drag **Saudade** onto **Applications**, and start it. macOS says it cannot verify the app. Open **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** beside "Saudade". From then on it opens like any other app.
  - `Saudade-…-macos-arm64.dmg`: Macs with Apple silicon (M1 and later).
  - `Saudade-…-macos-x64.dmg`: Macs with an Intel processor.
- **Windows 10 and 11** — run `Saudade-…-windows-x64-setup.exe`. If "Windows protected your PC" appears, click **More info** and then **Run anyway**. It installs for your user only, without administrator rights.

Everything stays on your computer: the app listens on `127.0.0.1` only and sends nothing anywhere. Step-by-step instructions, where your data is kept, and how to remove it: [docs/INSTALL.md]({REPO}/blob/main/docs/INSTALL.md).

`SHA256SUMS.txt` lists the checksum of each file.
