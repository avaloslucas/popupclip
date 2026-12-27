# PopupClip (v1.1.3)

Mini barra flotante nativa para **Linux / GNOME (Wayland + XWayland)** integrada al *system tray* (`AyatanaAppIndicator3`) y al portapapeles de GNOME, sin necesidad de `gnome-extensions`. Al seleccionar texto en cualquier ventana, aparece junto al cursor una barra flotante sin robar foco con acciones instantáneas.

📦 **Descargar `.AppImage` para Linux:** [Último Release (v1.1.3)](https://github.com/avaloslucas/popupclip/releases/latest)

## Novedades de la última versión (v1.1.3)

- **Ronda integral de QA en backend, concurrencia y seguridad:** saneamiento de las 13 variables de entorno de AppImage al lanzar apps/CLI, bloqueo exclusivo de instancia única (`fcntl.flock`), guardado atómico `0600` + `fsync` + `.json.bak` en `ConfigManager`, protección contra callbacks vencidos en `SelectionMonitor` y endurecimiento del actualizador anti *path-traversal* con detección de arquitectura.
- **Estabilidad y pulido en GTK3 (incluye `v1.1.1`):** cambio de idioma en vivo sin reiniciar corregido en `PreferencesWindow`, sincronización con el systray, reposicionamiento exacto en `TranslatePopover` y `SendToPopover`, guardia de descargas concurrentes en `UpdateDialog` y ventana única *Acerca de*.
- **Runtime C y empaquetado acelerados (incluye `v1.1.2`):** `appimage_runtime.c` endurecido (`sigprocmask`, limpieza garantizada en señales y soporte `--appimage-extract [patrón]`), compresión rápida SquashFS `zstd`, bytecode `.pyc` precompilado y caché del runtime por SHA-256. Ver historial completo en [CHANGELOG.md](CHANGELOG.md).

## Características principales

- **Wayland + XWayland sin extensiones de GNOME:** combina AT-SPI2 (`object:text-selection-changed`) con `Gtk.Clipboard` (`SELECTION_PRIMARY` y opcionalmente `Ctrl+C`).
- **Systray nativo (`AyatanaAppIndicator3`):** activar/pausar, invocar manualmente con el portapapeles actual, excluir la última app en 1 clic, historial rápido de recientes, Nota de Recortes y Preferencias.
- **Privacidad por defecto:** los gestores de contraseñas (`KeePassXC`, `Bitwarden`, `1Password`) vienen excluidos de fábrica y nunca se envía texto a la red salvo al pulsar *Buscar* o *Traducir*.

## Instalación rápida (Linux `.AppImage`)

1. Descargá `PopupClip-1.1.3-x86_64.AppImage` desde la sección [Releases](https://github.com/avaloslucas/popupclip/releases).
2. Dale permisos de ejecución y ejecutalo:
   ```bash
   chmod +x PopupClip-1.1.3-x86_64.AppImage
   ./PopupClip-1.1.3-x86_64.AppImage
   ```
3. Desde **Preferencias → General** o el menú del **systray**, pulsá **Instalar en el sistema** para integrarlo al menú de GNOME y al inicio automático mediante [appimage-setup](https://github.com/avaloslucas/appimage-setup).

## Ejecución y empaquetado desde el código fuente

```bash
# Ejecutar en modo desarrollo
./scripts/run.sh

# Ejecutar pruebas unitarias
python3 -m unittest discover -s tests -v

# Construir el .AppImage en dist/
./scripts/build-appimage.sh
```

## Apoyar el proyecto

Si este proyecto te resultó útil y querés colaborar con su desarrollo continuo, podés hacer una contribución voluntaria:

[![Contribuir con PayPal](https://img.shields.io/badge/Contribuir-PayPal-00457C?style=for-the-badge&logo=paypal&logoColor=white)](https://paypal.me/lavalos84)

## Licencia

© 2026 Dr. Lucas Serafín Ávalos. Publicado bajo licencia **MIT**. Ver el archivo [LICENSE](LICENSE) para más detalles.
