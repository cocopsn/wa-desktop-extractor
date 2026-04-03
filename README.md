# WA Desktop Extractor

Aplicación de escritorio para Windows que extrae conversaciones de **WhatsApp Desktop** (la app nativa de la Microsoft Store) y las exporta como texto formateado y legible.

> A diferencia de las extensiones de navegador, esta herramienta funciona con la **app nativa** de WhatsApp para Windows — sin necesidad de abrir el navegador.

```
╔══════════════════════════════════════════════════════╗
║  💬 Conversación de WhatsApp Desktop                 ║
║  📅 2 de abril de 2026                               ║
║  👤 Armando ↔ Sarah                                  ║
╚══════════════════════════════════════════════════════╝

  ─── Hoy ───

🟢 Armando (10:30):
   Hola! ¿cómo estás?

🔵 Sarah (10:31):
   Bien! ¿y tú?

🟢 Armando (10:32):
   ↩️ En respuesta a: "Bien! ¿y tú?"
   Todo bien, gracias

  ─── Estadísticas ───
  Total: 3 mensajes  ·  Armando: 2  ·  Sarah: 1
```

## Características

- **Extracción automática** con scroll configurable (abajo, arriba, o todo el chat)
- **Sin abrir el navegador** — usa la app nativa de WhatsApp Desktop
- **Texto limpio** — sin marcas de tiempo en medio del mensaje ni símbolos extra
- Indica multimedia: fotos, videos, audios, stickers, documentos
- Muestra respuestas citadas
- Estadísticas de mensajes al final
- Guardar como `.txt` o copiar al portapapeles

## Requisitos

- Windows 10 u 11
- [Python 3.8+](https://www.python.org/downloads/)
- [WhatsApp Desktop](https://apps.microsoft.com/detail/9NKSQGP7F2NH) (versión de la Microsoft Store)

## Instalación

```bash
# 1. Clonar o descargar el repositorio
git clone https://github.com/cocopsn/wa-desktop-extractor.git
cd wa-desktop-extractor

# 2. Instalar dependencias
pip install -r requirements.txt
```

## Uso

### Primera vez (configuración de una sola vez)

1. Ejecuta `lanzar.bat` (o `python extractor.py`)
2. Haz clic en **"🚀 Reiniciar WhatsApp con modo debug"**
3. Abre WhatsApp Desktop manualmente desde el menú Inicio
4. Cuando cargue, vuelve a la app — ya no necesitas repetir este paso

### Extracción

1. Abre el chat que quieres exportar en WhatsApp Desktop
2. Ejecuta `lanzar.bat`
3. Escribe tu nombre y el de la otra persona
4. Elige el modo de lectura:
   - **Desde aquí hacia abajo** — lee desde tu posición actual hacia abajo
   - **Desde aquí hacia arriba** — recupera mensajes anteriores
   - **Todo el chat** — sube al inicio y lee todo (para chats largos)
5. Haz clic en **"📋 Extraer Conversación"**
6. Copia o guarda el resultado

## ¿Por qué necesita "modo debug"?

WhatsApp Desktop usa el motor **Microsoft Edge WebView2** (no es Electron). La herramienta se conecta al protocolo Chrome DevTools (CDP) para inyectar JavaScript y leer los mensajes directamente del DOM — la misma técnica que usan las DevTools del navegador. La configuración se guarda en el registro de Windows y solo se aplica a WhatsApp.

## Dependencias

| Paquete | Uso |
|---------|-----|
| `requests` | Detectar la sesión CDP de WhatsApp |
| `websocket-client` | Comunicación con el protocolo CDP |
| `pyperclip` | Copiar al portapapeles |

## Proyectos relacionados

- [**wa-chat-extractor**](https://github.com/cocopsn/wa-chat-extractor) — Extensión para WhatsApp **Web** (en el navegador)
- [**ig-chat-extractor**](https://github.com/cocopsn/ig-chat-extractor) — Extensión para Instagram Web DMs

## Licencia

MIT
