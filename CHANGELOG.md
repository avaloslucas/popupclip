# Changelog — PopupClip

Todos los cambios relevantes de **PopupClip** (autor: Avalos Lucas Seraín `<avaloslucas@gmail.com>`) se versionan siguiendo Semantic Versioning (`MAJOR.MINOR.PATCH`).

## [1.0.3] — 2026-12-26
### Corregido
- Cierre instantáneo del popup al hacer clic fuera o desseleccionar texto en Chrome/Electron/Wayland mediante un vigilante ligero (`90 ms`, activo únicamente mientras la barra está visible) que detecta al instante cuando `get_n_selections()` cae a `0` o el nodo deja de mostrarse.
- Cierre inmediato sin retardo en `object:text-selection-changed` vacío, `window:activate`, `window:deactivate`, `object:state-changed:focused`, `object:text-caret-moved` y `mouse:button:1p` fuera de la barra, usando `startswith()` para manejar subtipos/dos puntos de `libatspi`.

## [1.0.2] — 2026-12-26
### Corregido
- El popup flotante ahora se oculta de inmediato al desseleccionar texto (eliminada comparación rota de identidad de proxies AT-SPI y agregado disparo al vaciarse `PRIMARY`).
- Cierre instantáneo al hacer clic fuera, mover el cursor de texto sin selección, enfocar otro elemento o cambiar de ventana/pestaña (`object:text-caret-moved`, `object:state-changed:focused`, `window:activate`).
- Corregido el *hover* congelado en `FloatingBar` provocado por coordenadas XWayland estancadas al volver sobre ventanas Wayland (que impedía también el auto-ocultado por tiempo).

## [1.0.1] — 2026-12-26
### Corregido
- Calibración automática de coordenadas AT-SPI en GNOME Wayland con escalado fraccional (`scale-monitor-framebuffer`), `xwayland-native-scaling` y HiDPI (incluyendo cuadrante superior izquierdo).
- Prioridad a `get_character_extents()` con escaneo interno saltando caracteres embebidos `U+FFFC` y respaldo `hypertext` en selecciones de Chrome/Firefox.
- Herencia del ancla AT-SPI en selecciones multipárrafo cuando `PRIMARY` llega después con todos los párrafos concatenados.
- Eliminación del bucle «cada vez más arriba» causado por coordenadas XWayland congeladas dentro del rectángulo reciente de `FloatingBar`.
- Exclusión de archivos `*.conflict-*` al empaquetar y generación automática de checksum `.sha256` en `scripts/build-appimage.sh`.

## [1.0.0] — 2026-12-26
### Añadido
- Aplicación standalone para GNOME y systray (`AyatanaAppIndicator3`) sin `gnome-extensions`, compatible con Wayland, XWayland y el portapapeles de GNOME.
- Mini barra flotante con acciones instantáneas: Buscar, Copiar sin formato, Traducir inline (ES ↔ EN), Abrir enlaces contextuales y Enviar a otra app con buscador en vivo.
- Envío secuencial sin instancias duplicadas vía subproceso aislado (LibreOffice UNO + AT-SPI `EditableText`) y ventana en vivo *Nota de Recortes*.
- Preferencias GTK3, diálogo *Acerca de*, ícono SVG propio y empaquetado `.AppImage` Type-2.
