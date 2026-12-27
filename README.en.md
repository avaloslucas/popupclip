<div align="center">
  <img src="assets/banner.svg" alt="PopupClip — Instant Floating Action Bar for GNOME" width="100%" />

  <br/><br/>

  [![Español](https://img.shields.io/badge/🇪🇸_Español-Leer_en_Español-1e293b?style=for-the-badge)](README.md)
  [![English](https://img.shields.io/badge/🇬🇧_English-Active-6d28d9?style=for-the-badge)](README.en.md)
  [![Download Linux](https://img.shields.io/badge/📦_Download_.AppImage-16a34a?style=for-the-badge)](https://github.com/avaloslucas/popupclip/releases/latest)

  <br/>
  <a href="https://github.com/avaloslucas/popupclip/releases/latest"><img src="https://img.shields.io/github/v/release/avaloslucas/popupclip?style=flat-square&color=6d28d9&label=release" alt="Release" /></a>
  <img src="https://img.shields.io/badge/GNOME-Wayland_&_X11-4f46e5?style=flat-square" alt="GNOME" />
  <img src="https://img.shields.io/badge/UI-Spanish_&_English-334155?style=flat-square" alt="ES/EN" />
</div>

---

# PopupClip (v1.1.4)

**Select any text in GNOME and act on it instantly without switching windows.** A lightweight floating action bar pops up next to your cursor (without stealing focus) so you can translate, search the web or Wikipedia, clean-copy, open links, send snippets to other apps, or collect notes in your *Scratchpad* — **no GNOME extensions needed**.

## ✨ What's New in v1.1.4

- **Guaranteed GNOME `.desktop` & autostart launcher sync on update (`sync_desktop_launchers()`):** atomically updates `~/.local/share/applications/` and `~/.config/autostart/`, removes stale `appimage-setup-popupclip-*.desktop` duplicates, cleans up older `.AppImage` files in `~/AppImages/`, refreshes `update-desktop-database`, and auto-repairs broken launchers silently at startup (`only_broken=True`).
- **Silent startup update check (`main.py`):** 100% quiet when up to date or offline (with a single 30 s retry after login) and clean notification + update dialog with no duplicate toast when a newer version is available. Full history in [CHANGELOG.md](CHANGELOG.md).

## Why PopupClip?

- **Instant actions on text selection:** translate inline, search Google/Wikipedia, copy plain text, open links/emails, or save clips to your *Scratchpad*.
- **Native Wayland & XWayland support without extensions:** integrated system tray icon to pause/resume, summon manually from clipboard, inspect recent history, or exclude an app in 1 click.
- **Live bilingual UI:** switch between **English and Spanish** instantly without restarting.
- **Privacy by default:** password managers (`KeePassXC`, `Bitwarden`, `1Password`) are excluded out of the box, and text is never sent over the network unless you explicitly click *Search* or *Translate*.

## Quick Start (Linux / GNOME)

1. Download `PopupClip-1.1.4-x86_64.AppImage` from **[Latest Release (v1.1.4)](https://github.com/avaloslucas/popupclip/releases/latest)**.
2. Make it executable and run it:
   ```bash
   chmod +x PopupClip-1.1.4-x86_64.AppImage
   ./PopupClip-1.1.4-x86_64.AppImage
   ```
3. From **Preferences → General** or the **system tray menu**, click **Install to system** to add it to GNOME's menu and autostart via **[appimage-setup](https://github.com/avaloslucas/appimage-setup/blob/main/README.en.md)**.

<details>
<summary><b>🛠️ Run & package from source (developers)</b></summary>

```bash
# Run in development mode
./scripts/run.sh

# Run unit tests
python3 -m unittest discover -s tests -v

# Build the .AppImage into dist/
./scripts/build-appimage.sh
```

</details>

## ❤️ Support the Project

If PopupClip speeds up your daily Linux workflow and you'd like to support ongoing development, you can make a voluntary contribution:

[![Support via PayPal](https://img.shields.io/badge/Support_via_PayPal-00457C?style=for-the-badge&logo=paypal&logoColor=white)](https://paypal.me/lavalos84)

## License

© 2026 Dr. Lucas Serafín Ávalos. Released under the **MIT License**. See [LICENSE](LICENSE) for details.
