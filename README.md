<div align="center">
  <img src="assets/banner.svg" alt="PopupClip — Barra flotante inteligente para GNOME" width="100%" />

  <br/><br/>

  [![Español](https://img.shields.io/badge/🇪🇸_Español-Activo-6d28d9?style=for-the-badge)](README.md)
  [![English](https://img.shields.io/badge/🇬🇧_English-Read_in_English-1e293b?style=for-the-badge)](README.en.md)
  [![Descargar Linux](https://img.shields.io/badge/📦_Descargar_.AppImage-16a34a?style=for-the-badge)](https://github.com/avaloslucas/popupclip/releases/latest)

  <br/>
  <a href="https://github.com/avaloslucas/popupclip/releases/latest"><img src="https://img.shields.io/github/v/release/avaloslucas/popupclip?style=flat-square&color=6d28d9&label=release" alt="Release" /></a>
  <img src="https://img.shields.io/badge/Linux-100%25_Wayland_Nativo-4f46e5?style=flat-square" alt="Wayland Nativo" />
  <img src="https://img.shields.io/badge/Idioma-Español_&_English-334155?style=flat-square" alt="ES/EN" />
</div>

---

# PopupClip (v2.0.0)

**Seleccioná cualquier texto en Linux Wayland y actuá al instante sin cambiar de ventana.** Aparece una mini barra flotante junto al cursor (sin robar foco) para traducir, buscar en la web o Wikipedia, copiar limpio, abrir enlaces, enviar fragmentos a otras aplicaciones o juntarlos en tu *Nota de Recortes* — **100 % Wayland nativo, sin extensiones**.

## ✨ Novedades de la última versión (v2.0.0)

- **Arquitectura 100 % Wayland nativo (`platform.py`, `clipboard.py`, `selection_monitor.py`, `main.py`, `tray.py`):** fuerza `GDK_BACKEND=wayland` y precarga `libgtk-layer-shell.so.0` antes de GTK; overlays, toasts y popovers nativos sobre `GtkLayerShell` (`Layer.OVERLAY`), portapapeles vía `wl-copy`/`wl-paste` (`data-control`), bandeja `StatusNotifierItem` (`AyatanaAppIndicator3`/`AppIndicator3`) e IPC nativo para **Hyprland, Sway, Niri y GNOME** (eliminados por completo todos los hacks legados de X11/XWayland).
- **Cierre inmediato y seguimiento preciso de foco en Wayland (`v1.2.1`):** detección asíncrona de vaciado de selección `PRIMARY` (`wl-paste --primary --list-types`), seguimiento por ID único de ventana (`address` en Hyprland / `id` en Sway) y respaldo inteligente para terminales sin AT-SPI (`foot`, `kitty`, `alacritty`).
- **Sistema autoaprendible `fixit` (`scripts/fixit.sh`, `scripts/fixit_rules.json`):** auditoría de 5 pilares (`--quick`, `--full`, `--repair`, `--auto`) y comando `--learn` para convertir cada corrección en una regla de regresión verificable automáticamente.
- Ver historial completo en [CHANGELOG.md](CHANGELOG.md).

## ¿Qué podés hacer con PopupClip?

- **Acciones instantáneas al seleccionar texto:** traducir en línea, buscar en Google/Wikipedia, copiar texto sin formato, abrir URLs/correos o guardar recortes en tu *Nota de Recortes*.
- **100 % Wayland nativo sin extensiones:** funciona en Hyprland, Sway, Niri, COSMIC, KDE Plasma y GNOME con `GtkLayerShell` + `wl-clipboard` e integración directa al *system tray*.
- **Bilingüe en vivo:** cambiá entre **Español e Inglés** en cualquier momento sin reiniciar.
- **Privacidad de fábrica:** los gestores de contraseñas (`KeePassXC`, `Bitwarden`, `1Password`) vienen excluidos por defecto y nunca se envía texto a internet salvo al pulsar *Buscar* o *Traducir*.

## Cómo instalarlo en 3 pasos (Linux Wayland)

1. Descargá `PopupClip-2.0.0-x86_64.AppImage` desde **[Último Release (v2.0.0)](https://github.com/avaloslucas/popupclip/releases/latest)**.
2. Dale permiso de ejecución y abrilo:
   ```bash
   chmod +x PopupClip-2.0.0-x86_64.AppImage
   ./PopupClip-2.0.0-x86_64.AppImage
   ```
3. Desde **Preferencias → General** o el menú del **systray**, tocá **Instalar en el sistema** para sumarlo al menú de aplicaciones y al inicio automático mediante **[appimage-setup](https://github.com/avaloslucas/appimage-setup)**.

<details>
<summary><b>🛠️ Ejecución y empaquetado desde el código fuente (desarrolladores)</b></summary>

```bash
# Ejecutar en modo desarrollo
./scripts/run.sh

# Ejecutar pruebas unitarias
python3 -m unittest discover -s tests -v

# Construir el .AppImage en dist/
./scripts/build-appimage.sh
```

</details>

## ❤️ Apoyar el proyecto

Si este proyecto te resultó útil y querés colaborar con su desarrollo continuo, podés hacer una contribución voluntaria:

[![Contribuir con PayPal](https://img.shields.io/badge/Contribuir_con_PayPal-00457C?style=for-the-badge&logo=paypal&logoColor=white)](https://paypal.me/lavalos84)

## Licencia

© 2026 Dr. Lucas Serafín Ávalos. Publicado bajo licencia **MIT**. Ver el archivo [LICENSE](LICENSE) para más detalles.
