# PopupClip (v1.0.0)

Mini barra flotante nativa para **Linux / GNOME (Wayland + XWayland)** integrada al *system tray* (`AyatanaAppIndicator3`) y al portapapeles de GNOME, sin necesidad de `gnome-extensions`. Al seleccionar texto en cualquier ventana, aparece junto al cursor una barra flotante sin robar foco con acciones instantáneas.

📦 **Descargar `.AppImage` para Linux:** [Último Release (v1.0.0)](https://github.com/avaloslucas/popupclip/releases/latest)

## Novedades de la última versión (v1.0.0)

- **Primera publicación oficial (`v1.0.0`) en formato `.AppImage` liviano y autocontenido:** runtime Type-2 nativo sin dependencia de `libfuse2`, con ícono SVG y metadatos AppStream.
- **Acciones instantáneas al seleccionar texto (Wayland + XWayland):** búsqueda web configurable, copia de texto plano limpio UTF-8 sin formato, traductor flotante inline (auto-cambio **Español ↔ Inglés** con Google Translate, LibreTranslate, DeepL o CLI), apertura directa de enlaces/correos/rutas y menú buscable **"Enviar a otra app"** con pegado secuencial (LibreOffice UNO / AT-SPI2) y **Nota de Recortes** en vivo.
- **Instalación y desinstalación en 1 clic (`appimage-setup` embebido):** botón dinámico **Instalar / Desinstalar del sistema** en Preferencias y en el systray, con integración al menú de GNOME e inicio automático opcional.
- **Actualizador integrado desde GitHub Releases:** verificación automática y manual de nuevas versiones, notificación de escritorio, descarga verificada por **SHA-256** y reinicio limpio.

## Características principales

- **Wayland + XWayland sin extensiones de GNOME:** combina AT-SPI2 (`object:text-selection-changed`) con `Gtk.Clipboard` (`SELECTION_PRIMARY` y opcionalmente `Ctrl+C`).
- **Systray nativo (`AyatanaAppIndicator3`):** activar/pausar, invocar manualmente con el portapapeles actual, excluir la última app en 1 clic, historial rápido de recientes, Nota de Recortes y Preferencias.
- **Privacidad por defecto:** los gestores de contraseñas (`KeePassXC`, `Bitwarden`, `1Password`) vienen excluidos de fábrica y nunca se envía texto a la red salvo al pulsar *Buscar* o *Traducir*.

## Instalación rápida (Linux `.AppImage`)

1. Descargá `PopupClip-1.0.0-x86_64.AppImage` desde la sección [Releases](https://github.com/avaloslucas/popupclip/releases).
2. Dale permisos de ejecución y ejecutalo:
   ```bash
   chmod +x PopupClip-1.0.0-x86_64.AppImage
   ./PopupClip-1.0.0-x86_64.AppImage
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
