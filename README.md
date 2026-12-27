<div align="center">
  <img src="assets/banner.svg" alt="PopupClip — Barra flotante inteligente para GNOME" width="100%" />

  <br/><br/>

  [![Español](https://img.shields.io/badge/🇪🇸_Español-Activo-6d28d9?style=for-the-badge)](README.md)
  [![English](https://img.shields.io/badge/🇬🇧_English-Read_in_English-1e293b?style=for-the-badge)](README.en.md)
  [![Descargar Linux](https://img.shields.io/badge/📦_Descargar_.AppImage-16a34a?style=for-the-badge)](https://github.com/avaloslucas/popupclip/releases/latest)

  <br/>
  <a href="https://github.com/avaloslucas/popupclip/releases/latest"><img src="https://img.shields.io/github/v/release/avaloslucas/popupclip?style=flat-square&color=6d28d9&label=release" alt="Release" /></a>
  <img src="https://img.shields.io/badge/GNOME-Wayland_&_X11-4f46e5?style=flat-square" alt="GNOME" />
  <img src="https://img.shields.io/badge/Idioma-Español_&_English-334155?style=flat-square" alt="ES/EN" />
</div>

---

# PopupClip (v1.1.6)

**Seleccioná cualquier texto en GNOME y actuá al instante sin cambiar de ventana.** Aparece una mini barra flotante junto al cursor (sin robar foco) para traducir, buscar en la web o Wikipedia, copiar limpio, abrir enlaces, enviar fragmentos a otras aplicaciones o juntarlos en tu *Nota de Recortes* — **sin instalar extensiones de GNOME**.

## ✨ Novedades de la última versión (v1.1.6)

- **Selector persistente de idioma destino en el panel de Traducción (`EN → [Español ▾]`):** elegí al vuelo entre 10 idiomas frecuentes (o tu código personalizado) directamente en el encabezado del popover, retraduciendo al instante y guardando `translate_target_lang` en `config.json` para futuras traducciones.
- **Resiliencia automática frente a `HTTP 429` y caché LRU (incluye `v1.1.5`):** respaldo automático transparente con **MyMemory** (gratuito, sin clave, también elegible en Ajustes) cuando Google Translate limita peticiones o falla, caché LRU en memoria (128 traducciones / 15 min) y mensajes de error limpios y bilingües sin HTML crudo. Ver historial completo en [CHANGELOG.md](CHANGELOG.md).

## ¿Qué podés hacer con PopupClip?

- **Acciones instantáneas al seleccionar texto:** traducir en línea, buscar en Google/Wikipedia, copiar texto sin formato, abrir URLs/correos o guardar recortes en tu *Nota de Recortes*.
- **Funciona en Wayland y XWayland sin extensiones:** integrado nativamente al *system tray* para pausar, invocar con el portapapeles actual, ver historial reciente o excluir una app en 1 clic.
- **Bilingüe en vivo:** cambiá entre **Español e Inglés** en cualquier momento sin reiniciar.
- **Privacidad de fábrica:** los gestores de contraseñas (`KeePassXC`, `Bitwarden`, `1Password`) vienen excluidos por defecto y nunca se envía texto a internet salvo al pulsar *Buscar* o *Traducir*.

## Cómo instalarlo en 3 pasos (Linux / GNOME)

1. Descargá `PopupClip-1.1.6-x86_64.AppImage` desde **[Último Release (v1.1.6)](https://github.com/avaloslucas/popupclip/releases/latest)**.
2. Dale permiso de ejecución y abrilo:
   ```bash
   chmod +x PopupClip-1.1.6-x86_64.AppImage
   ./PopupClip-1.1.6-x86_64.AppImage
   ```
3. Desde **Preferencias → General** o el menú del **systray**, tocá **Instalar en el sistema** para sumarlo al menú de GNOME y al inicio automático mediante **[appimage-setup](https://github.com/avaloslucas/appimage-setup)**.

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
