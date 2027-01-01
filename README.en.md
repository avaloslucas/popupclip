<div align="center">
  <img src="assets/banner.svg" alt="PopupClip — Instant Floating Action Bar for GNOME" width="100%" />

  <br/><br/>

  [![Español](https://img.shields.io/badge/🇪🇸_Español-Leer_en_Español-1e293b?style=for-the-badge)](README.md)
  [![English](https://img.shields.io/badge/🇬🇧_English-Active-6d28d9?style=for-the-badge)](README.en.md)
  [![Download Linux](https://img.shields.io/badge/📦_Download_.AppImage-16a34a?style=for-the-badge)](https://github.com/avaloslucas/popupclip/releases/latest)

  <br/>
  <a href="https://github.com/avaloslucas/popupclip/releases/latest"><img src="https://img.shields.io/github/v/release/avaloslucas/popupclip?style=flat-square&color=6d28d9&label=release" alt="Release" /></a>
  <img src="https://img.shields.io/badge/Linux-100%25_Native_Wayland-4f46e5?style=flat-square" alt="Native Wayland" />
  <img src="https://img.shields.io/badge/UI-Spanish_&_English-334155?style=flat-square" alt="ES/EN" />
</div>

---

# PopupClip (v2.0.0)

**Select any text on Linux Wayland and act on it instantly without switching windows.** A lightweight floating action bar pops up next to your cursor (without stealing focus) so you can translate, search the web or Wikipedia, clean-copy, open links, send snippets to other apps, or collect notes in your *Scratchpad* — **100% native Wayland, zero extensions needed**.

## ✨ What's New in v2.0.0

- **100% Native Wayland Architecture (`platform.py`, `clipboard.py`, `selection_monitor.py`, `main.py`, `tray.py`):** enforces `GDK_BACKEND=wayland` and preloads `libgtk-layer-shell.so.0` before GTK; native `GtkLayerShell` (`Layer.OVERLAY`) floating bar, toasts, and popovers, `wl-copy`/`wl-paste` (`data-control`) clipboard watcher, `StatusNotifierItem` (`AyatanaAppIndicator3`/`AppIndicator3`) tray, and direct compositor IPC for **Hyprland, Sway, Niri, and GNOME** (all legacy X11/XWayland workarounds removed).
- **Instant dismiss & accurate window focus tracking (`v1.2.1`):** asynchronous `PRIMARY` selection-cleared detection (`wl-paste --primary --list-types`), unique window-ID focus tracking (`address` on Hyprland / `id` on Sway), and smart dismiss fallback for non-AT-SPI terminals (`foot`, `kitty`, `alacritty`).
- **Self-learning `fixit` audit suite (`scripts/fixit.sh`, `scripts/fixit_rules.json`):** 5-pillar QA/SAST/DAST check (`--quick`, `--full`, `--repair`, `--auto`) with `--learn` to persist regression rules automatically.
- Full history in [CHANGELOG.md](CHANGELOG.md).

## Why PopupClip?

- **Instant actions on text selection:** translate inline, search Google/Wikipedia, copy plain text, open links/emails, or save clips to your *Scratchpad*.
- **100% Native Wayland without extensions:** works across Hyprland, Sway, Niri, COSMIC, KDE Plasma, and GNOME using `GtkLayerShell` + `wl-clipboard` and native system tray integration.
- **Live bilingual UI:** switch between **English and Spanish** instantly without restarting.
- **Privacy by default:** password managers (`KeePassXC`, `Bitwarden`, `1Password`) are excluded out of the box, and text is never sent over the network unless you explicitly click *Search* or *Translate*.

## Quick Start (Linux Wayland)

1. Download `PopupClip-2.0.0-x86_64.AppImage` from **[Latest Release (v2.0.0)](https://github.com/avaloslucas/popupclip/releases/latest)**.
2. Make it executable and run it:
   ```bash
   chmod +x PopupClip-2.0.0-x86_64.AppImage
   ./PopupClip-2.0.0-x86_64.AppImage
   ```
3. From **Preferences → General** or the **system tray menu**, click **Install to system** to add it to your desktop launcher and autostart via **[appimage-setup](https://github.com/avaloslucas/appimage-setup/blob/main/README.en.md)**.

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
