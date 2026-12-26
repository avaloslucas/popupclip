# Changelog — PopupClip

Todos los cambios relevantes de **PopupClip** (autor: Avalos Lucas Seraín `<avaloslucas@gmail.com>`) se versionan siguiendo Semantic Versioning (`MAJOR.MINOR.PATCH`).

## [1.1.0] — 2026-12-26
### Añadido
- **Interfaz bilingüe Español / Inglés en vivo** (`popupclip/i18n.py` + clave `ui_language`: `auto`, `es`, `en`): cambia al instante sin reiniciar desde **Ajustes → General → Idioma de la aplicación** o desde el menú del systray (**Idioma (ES / EN)**).
- Traducción completa de toda la experiencia: barra flotante, panel de Traducción, selector *Enviar a otra app*, *Nota de Recortes*, *Ajustes*, *Acerca de*, diálogo de actualizaciones, notificaciones, mensajes de estado y buscador Wikipedia (`es.wikipedia.org` / `en.wikipedia.org`).

## [1.0.5] — 2026-12-26
### Corregido
- **Permanece visible mientras el texto esté seleccionado**: `auto_hide_ms` ahora es `0` por defecto (con migración automática de configuraciones previas `8000` → `0`); se eliminaron cierres prematuros por escaneos BFS truncados (`scan_complete`), eventos `focused`/`caret`/`activate` de otros nodos o apps mientras la selección sigue activa, scroll fuera del viewport (`SHOWING`) y re-renderizado DOM (re-vinculación automática dentro del frame activo).
- **Desaparece al instante al actuar, desseleccionar o hacer clic afuera**: `FloatingBar.hide()` y `note_action_executed()` corren antes de lanzar cualquier acción (cancelando temporizadores pendientes con enfriamiento breve); `wake_atspi_frame()` ahora despierta también pestañas `DOCUMENT_WEB` anidadas dentro de Chrome/Electron, poda pestañas/botones en BFS, protege contra clics sobre la barra en escalado fraccional y cierra popovers sin foco al desseleccionar.
### Mejorado
- **Ajustes simplificados al estilo GNOME**: ventana rediseñada de 5 pestañas sobrecargadas a 3 pestañas limpias (`General`, `Acciones`, `Sistema`) en una `HeaderBar` con tarjetas agrupadas, lenguaje claro sin jerga técnica, banner contextual de accesibilidad solo cuando hace falta y secciones `Opciones avanzadas` plegadas por defecto.

## [1.0.4] — 2026-12-26
### Corregido
- **Activación automática del árbol AT-SPI de Chrome y Electron en Wayland**: despierta suavemente los frames con carga perezosa (`get_attributes()` + `clear_cache()`) sin activar `screen-reader-enabled` ni Orca, haciendo que Chrome y Electron emitan eventos reales de selección/deselección y coordenadas precisas.
- **Descubrimiento BFS del nodo y ventana activa en selecciones `PRIMARY`**: cuando una selección llega solo por `PRIMARY`, identifica el frame activo y busca el nodo seleccionado con un recorrido acotado (`find_selected_text_node_in_frame`), con reintento tras la activación perezosa y verificación de pérdida de `StateType.ACTIVE` y `object:state-changed:active`.
- **Cierre incondicional al desseleccionar**: eliminada la guarda de *hover* en `_on_selection_cleared` que podía dejar la barra pegada indefinidamente cuando `auto_hide_ms=0`, e invalidación de caché de `libatspi` (`clear_cache()`) en cada chequeo activo (`80 ms`).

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
