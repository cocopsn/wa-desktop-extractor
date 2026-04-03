#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WA Desktop Extractor v1.0
Extrae conversaciones de WhatsApp Desktop (Windows) via Chrome DevTools Protocol.

WhatsApp Desktop es una app Electron (= Chromium), por lo que se puede
conectar via CDP y ejecutar JS directamente en la página, igual que la extensión.
"""

import sys
import os
import re
import time
import json
import threading
import subprocess
import winreg
from pathlib import Path
from datetime import datetime

# ── Auto-instalar dependencias ────────────────────────────────────────────────
def _pip_install(*packages):
    for pkg in packages:
        mod = re.sub(r"[><=\[!].*", "", pkg).replace("-", "_")
        try:
            __import__(mod)
        except ImportError:
            print(f"[setup] Instalando {pkg}...")
            subprocess.check_call(
                [sys.executable, "-m", "pip", "install", pkg, "-q"],
                stdout=subprocess.DEVNULL,
            )

_pip_install("requests", "websocket-client", "pyperclip")

import requests          # type: ignore
import websocket         # type: ignore  (websocket-client package)
import pyperclip         # type: ignore
import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox, filedialog

# ── Constantes ────────────────────────────────────────────────────────────────
CDP_PORT = 9222
CDP_BASE = f"http://127.0.0.1:{CDP_PORT}"

# ── JS de extracción — arquitectura chunked ──────────────────────────────────
# En vez de una sola promesa JS de larga duración (que muere con "Execution
# context was destroyed"), usamos tres snippets síncronos cortos que Python
# llama en un loop. Cada llamada tarda milisegundos → sin riesgo de timeout.

# 1. Inyectar helpers una sola vez
WA_SETUP_JS = r"""
(function() {
  function findContainer() {
    var main = document.querySelector('#main');
    if (!main) return null;
    var best = null, bestScore = 0;
    main.querySelectorAll('div').forEach(function(d) {
      if (d.scrollHeight <= d.clientHeight + 30) return;
      var n = d.querySelectorAll('.message-in,.message-out').length;
      if (n > bestScore) { bestScore = n; best = d; }
    });
    return best;
  }

  function readVisible(scroller) {
    var msgs = [];
    scroller.querySelectorAll('[role="row"]').forEach(function(row) {
      var rect = row.getBoundingClientRect();
      if (rect.bottom < -300 || rect.top > window.innerHeight + 300) return;
      if (row.querySelector('.message-in,.message-out')) return;
      var text = (row.innerText || '').trim();
      if (text && text.length < 80) {
        var isDate = /^(hoy|ayer|today|yesterday|\d{1,2}[\/\-]\d{1,2}|\d{1,2}\s+de\s+\w+)/i.test(text);
        if (isDate) msgs.push({ type:'time', text:text, _key:'t:'+text, _top:rect.top });
      }
    });
    scroller.querySelectorAll('.message-in,.message-out').forEach(function(el) {
      var rect = el.getBoundingClientRect();
      if (rect.bottom < -300 || rect.top > window.innerHeight + 300) return;
      var sender = el.classList.contains('message-out') ? 'me' : 'them';
      var time = null, senderName = null;
      var pp = el.querySelector('[data-pre-plain-text]');
      if (pp) {
        var pre = pp.getAttribute('data-pre-plain-text') || '';
        var tm = pre.match(/\[(\d{1,2}:\d{2}(?:\s*[ap]\.?\s*m\.?)?)/i);
        if (tm) time = tm[1];
        var nm = pre.match(/\]\s*(.+?):\s*$/);
        if (nm) senderName = nm[1].trim();
      }
      var replyTo = null;
      var qel = el.querySelector('[data-testid="quoted-message"],.quoted-mention');
      if (!qel) qel = el.querySelector('.reply,._quoted,[class*="quoted"]');
      if (qel) {
        var qLines = (qel.innerText||qel.textContent||'').trim().split('\n').map(function(l){return l.trim();}).filter(Boolean);
        replyTo = qLines.length > 1 ? qLines.slice(1).join(' ') : qLines[0] || '';
      }
      var text = '';
      (function() {
        var clone = el.cloneNode(true);
        ['[data-testid="quoted-message"]','.quoted-mention','.reply','._quoted','[class*="quoted"]',
         '[data-icon]','[data-testid="msg-meta"]','img[src^="data:"]','audio','video'
        ].forEach(function(sel){
          clone.querySelectorAll(sel).forEach(function(n){ n.parentNode && n.parentNode.removeChild(n); });
        });
        var te = clone.querySelector('.selectable-text');
        if (te) {
          var spans = te.querySelectorAll('span[dir]');
          if (spans.length) {
            var parts = [], seen = new Set();
            spans.forEach(function(s) {
              var t = (s.textContent||'').trim();
              if (!t || /^\d{1,2}:\d{2}/.test(t)) return;
              if (!seen.has(t)) { seen.add(t); parts.push(t); }
            });
            if (parts.length) { text = parts.join(' '); return; }
          }
          text = (te.textContent||'').trim();
          if (text) return;
        }
        text = (clone.innerText||clone.textContent||'').trim();
      })();
      if (text) {
        text = text
          .replace(/\btail-(in|out|round)\b/gi,'')
          .replace(/\bmsg-dblcheck\b|\bmsg-check\b|\bmsg-time\b/gi,'')
          .replace(/\s*\d{1,2}:\d{2}(?:\s*[AaPp][Mm])?\s*/g,' ')
          .replace(/\s+/g,' ').trim();
      }
      var media = [];
      if (el.querySelector('[data-icon="audio-play"],[data-icon="ptt"],[data-testid="audio-play"]')) media.push('audio');
      if (el.querySelector('video,[data-testid="video-thumb"]')) media.push('video');
      if (el.querySelector('[data-testid="image-thumb"],img[src*="blob:"]')) media.push('foto');
      if (el.querySelector('[data-testid="sticker"]')) media.push('sticker');
      if (el.querySelector('[data-testid="document-thumb"],[data-icon="document"]')) media.push('documento');
      if (el.querySelector('[data-testid="location"]')) media.push('ubicación');
      if (!text && !media.length) {
        var rawInner = (el.innerText||el.textContent||'').trim();
        if (/eliminó|deleted|borró/i.test(rawInner)) text = '[Mensaje eliminado]';
      }
      if (!text && !media.length) return;
      text = text.replace(/\s+/g,' ').trim();
      var key = sender+':'+(time||'')+':'+((text||media.join(','))).slice(0,80);
      msgs.push({type:'msg',sender:sender,text:text,time:time,
                 senderName:senderName,replyTo:replyTo,media:media,_key:key,_top:rect.top});
    });
    msgs.sort(function(a,b){return a._top-b._top;});
    return msgs;
  }

  window.__wa = { findContainer:findContainer, readVisible:readVisible };
  window.__waExtractAbort = false;
  return 'OK';
})()
"""

# 2. Inicializar scroller (llamar una vez antes del loop)
WA_INIT_JS = r"""
(function() {
  if (!window.__wa) return {error:'Helpers no inicializados'};
  var s = window.__wa.findContainer();
  if (!s) return {error:'No se encontró el chat. ¿Tienes un chat abierto?'};
  window.__waScroller = s;
  window.__waScrollPrev = s.scrollTop;
  window.__waScrollStuck = 0;
  return {ok:true, scrollTop:s.scrollTop, scrollHeight:s.scrollHeight};
})()
"""

# 3. Leer mensajes visibles (síncrono, rápido)
WA_READ_JS = r"""
(function() {
  var s = window.__waScroller;
  if (!s) return [];
  return window.__wa.readVisible(s);
})()
"""

# 4. Scroll un paso (síncrono) — se formatea con direction (+1 o -1)
WA_SCROLL_JS = """
(function() {{
  var s = window.__waScroller;
  if (!s || window.__waExtractAbort) return {{done:true}};
  var step = s.clientHeight * 0.75;
  var prev = window.__waScrollPrev || 0;
  s.scrollTop += {direction} * step;
  var newPos = s.scrollTop;
  if (Math.abs(newPos - prev) < 5) {{
    window.__waScrollStuck = (window.__waScrollStuck||0) + 1;
    if (window.__waScrollStuck >= 3) return {{done:true}};
  }} else {{
    window.__waScrollStuck = 0;
  }}
  window.__waScrollPrev = newPos;
  return {{done:false, pos:newPos}};
}})()
"""

# 5. Scroll al tope (para modo "full")
WA_SCROLL_TOP_JS = r"""
(function() {
  var s = window.__waScroller;
  if (!s) return {done:true};
  var prev = s.scrollTop;
  s.scrollTop = 0;
  return {moved: Math.abs(s.scrollTop - prev) > 5};
})()
"""


# ── Descubrir WhatsApp Desktop ────────────────────────────────────────────────

def _ps(command):
    """Ejecuta un comando PowerShell y devuelve stdout limpio."""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=10,
        )
        return r.stdout.strip()
    except Exception:
        return ""


def find_whatsapp_exe():
    """
    Encuentra el ejecutable de WhatsApp Desktop.
    Prioriza buscar el proceso ya en ejecución (funciona con versión Store/WebView2).
    """
    # 1. Proceso en ejecución → path real (funciona con Store y classic)
    #    Get-Process no necesita permisos especiales
    path = _ps(
        "Get-Process -Name WhatsApp -ErrorAction SilentlyContinue "
        "| Where-Object {$_.Path} "
        "| Select-Object -First 1 -ExpandProperty Path"
    )
    if path:
        return path

    # 2. WMI/CIM — también devuelve rutas de procesos Store
    path = _ps(
        "(Get-CimInstance Win32_Process -Filter \"Name='WhatsApp.exe'\" "
        "| Select-Object -First 1).ExecutablePath"
    )
    if path:
        return path

    # 3. Rutas de instalación classic (no-Store)
    localapp = os.environ.get("LOCALAPPDATA", "")
    appdata  = os.environ.get("APPDATA", "")
    for candidate in [
        Path(localapp) / "WhatsApp" / "WhatsApp.exe",
        Path(appdata)  / "WhatsApp" / "WhatsApp.exe",
        Path("C:/Program Files/WhatsApp/WhatsApp.exe"),
        Path("C:/Program Files (x86)/WhatsApp/WhatsApp.exe"),
    ]:
        try:
            if candidate.exists():
                return str(candidate)
        except (PermissionError, OSError):
            pass

    # 4. AppUserModelID de la tienda → ruta via Get-StartApps
    app_id = _ps(
        "(Get-StartApps | Where-Object {$_.Name -like '*WhatsApp*'} "
        "| Select-Object -First 1).AppID"
    )
    if app_id:
        # Guardamos el AppID con prefijo especial para que launch lo detecte
        return f"__store__:{app_id}"

    return None


def _is_store_path(path):
    return path and path.startswith("__store__:")


def is_whatsapp_running():
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WhatsApp.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        return "WhatsApp.exe" in r.stdout
    except Exception:
        return False


def kill_whatsapp():
    try:
        subprocess.run(
            ["taskkill", "/F", "/IM", "WhatsApp.exe"],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
    except Exception:
        pass
    time.sleep(2)


def enable_webview2_debug_registry():
    """
    Activa el debug de WebView2 via clave de registro de políticas.

    Este es el método correcto para apps de Microsoft Store (AppContainer),
    que ignoran las variables de entorno del usuario.  WebView2 lee esta
    clave ANTES de iniciar el sandbox, así que sí funciona.

    Clave:  HKCU\\Software\\Policies\\Microsoft\\Edge\\WebView2\\AdditionalBrowserArguments
    Valor:  * = --remote-debugging-port=9222
    (el * aplica a todas las instancias de WebView2 del usuario)
    """
    reg_path = r"Software\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
    try:
        key = winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, reg_path, 0,
            winreg.KEY_WRITE | winreg.KEY_CREATE_SUB_KEY,
        )
        winreg.SetValueEx(key, "*", 0, winreg.REG_SZ,
                  f"--remote-debugging-port={CDP_PORT} --remote-allow-origins=*")
        winreg.CloseKey(key)
        return True
    except Exception:
        return False


def disable_webview2_debug_registry():
    """Elimina la clave de debug (limpieza opcional)."""
    reg_path = r"Software\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_WRITE)
        winreg.DeleteValue(key, "*")
        winreg.CloseKey(key)
    except Exception:
        pass


def launch_whatsapp_debug(exe_path):
    """
    Prepara y lanza WhatsApp con CDP habilitado.
    Usa la clave de registro de políticas WebView2 (funciona con Store/AppContainer).
    """
    # Método principal: registro de políticas (funciona con Store apps)
    enable_webview2_debug_registry()

    # También env var como fallback para versiones classic
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={CDP_PORT} --remote-allow-origins=*"

    if _is_store_path(exe_path):
        # Versión Store: no podemos lanzar directamente, lo hará el usuario
        return False
    else:
        # Versión classic: Popen con env
        env = os.environ.copy()
        env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={CDP_PORT} --remote-allow-origins=*"
        try:
            subprocess.Popen(
                [exe_path], env=env,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            return True
        except Exception:
            return False


def is_cdp_available():
    """Comprueba si ya hay un servidor CDP en el puerto configurado."""
    try:
        r = requests.get(f"{CDP_BASE}/json/version", timeout=1.5)
        return r.ok
    except Exception:
        return False


def wait_for_cdp(timeout=50, status_cb=None):
    """Espera hasta que CDP esté disponible. Devuelve True si logró conectar."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_cdp_available():
            return True
        if status_cb:
            remaining = max(0, int(deadline - time.time()))
            status_cb(f"Esperando WhatsApp... {remaining}s restantes")
        time.sleep(1.5)
    return False


def get_wa_page():
    """Obtiene la info de la página principal de WhatsApp en CDP."""
    try:
        r = requests.get(f"{CDP_BASE}/json/list", timeout=5)
        pages = r.json()
    except Exception:
        return None

    main_page = None
    for page in pages:
        url    = page.get("url", "")
        ptype  = page.get("type", "")
        ws_url = page.get("webSocketDebuggerUrl", "")
        if not ws_url:
            continue
        if "devtools://" in url or ptype == "browser":
            continue
        # Priorizar páginas con "whatsapp" en la URL
        if main_page is None:
            main_page = page
        if "whatsapp" in url.lower() or ptype == "page":
            main_page = page
            break

    return main_page


# ── Sesión CDP ────────────────────────────────────────────────────────────────

class CDPSession:
    """Conexión WebSocket al Chrome DevTools Protocol."""

    def __init__(self, ws_url, timeout=300):
        self._ws = websocket.WebSocket()
        # timeout=None → bloquea indefinidamente (sin límite de tiempo)
        self._ws.settimeout(timeout)  # None es válido en websocket-client
        # suppress_origin=True evita enviar el header Origin,
        # lo que evita el check de CORS en CDP (necesario cuando
        # WhatsApp no se inició con --remote-allow-origins=*)
        self._ws.connect(ws_url, suppress_origin=True)
        self._id = 1

    def call(self, method, params=None):
        msg_id = self._id
        self._id += 1
        self._ws.send(json.dumps({
            "id": msg_id,
            "method": method,
            "params": params or {},
        }))
        while True:
            data = json.loads(self._ws.recv())
            if data.get("id") == msg_id:
                if "error" in data:
                    raise RuntimeError(f"CDP error: {data['error'].get('message','')}")
                return data.get("result", {})

    def eval(self, expression, await_promise=False, timeout_ms=120_000):
        result = self.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
            "timeout": timeout_ms,
        })
        obj = result.get("result", {})
        if obj.get("subtype") == "error":
            raise RuntimeError(f"JS error: {obj.get('description','')}")
        return obj.get("value")

    def close(self):
        try:
            self._ws.close()
        except Exception:
            pass


def _poll_progress(ws_url, update_cb, stop_evt):
    """Hilo de fondo: sondea el progreso de extracción vía una segunda conexión CDP."""
    try:
        cdp = CDPSession(ws_url, timeout=10)
        while not stop_evt.is_set():
            try:
                count  = cdp.eval("window.__waExtractCount || 0") or 0
                status = cdp.eval("window.__waExtractStatus || ''") or ""
                if update_cb:
                    update_cb(int(count), str(status))
            except Exception:
                pass
            stop_evt.wait(1.5)
        cdp.close()
    except Exception:
        pass


# ── Formateo de texto ──────────────────────────────────────────────────────────

_MESES_ES = {
    1:"enero",2:"febrero",3:"marzo",4:"abril",5:"mayo",6:"junio",
    7:"julio",8:"agosto",9:"septiembre",10:"octubre",11:"noviembre",12:"diciembre"
}

def _fecha_es(dt=None):
    dt = dt or datetime.now()
    return f"{dt.day} de {_MESES_ES[dt.month]} de {dt.year}"


def format_conversation(messages, opts):
    my_name    = opts.get("my_name", "Yo")
    their_name = opts.get("their_name", "Ella")

    lines = [
        "╔" + "═" * 54 + "╗",
        "║  💬 Conversación de WhatsApp Desktop" + " " * 17 + "║",
        "║  📅 " + _fecha_es().ljust(49) + "║",
        "║  👤 " + f"{my_name} ↔ {their_name}".ljust(49) + "║",
        "╚" + "═" * 54 + "╝",
        "",
    ]

    last_sender = None
    for m in messages:
        if m.get("type") == "time":
            if opts.get("timestamps", True):
                lines += ["", f"  ─── {m['text']} ───", ""]
            last_sender = None
            continue

        if m.get("type") != "msg":
            continue

        sender = m.get("sender", "")
        if sender == "me":
            name = my_name
        elif m.get("senderName"):
            name = m["senderName"]
        else:
            name = their_name

        is_new = name != last_sender
        if is_new:
            lines.append("")
            icon = "🟢" if sender == "me" else "🔵"
            ts   = f" ({m['time']})" if m.get("time") and opts.get("timestamps", True) else ""
            lines.append(f"{icon} {name}{ts}:")
        elif m.get("time") and opts.get("timestamps", True):
            lines.append(f"     [{m['time']}]")

        if m.get("replyTo") and opts.get("replies", True):
            short = m["replyTo"][:48] + ("…" if len(m["replyTo"]) > 48 else "")
            lines.append(f'   ↩️ En respuesta a: "{short}"')

        if m.get("text"):
            words = m["text"].split()
            line  = "   "
            for w in words:
                if len(line + " " + w) > 68 and line.strip():
                    lines.append(line)
                    line = "   " + w
                else:
                    line += (" " if line.strip() else "") + w
            if line.strip():
                lines.append(line)

        if opts.get("media", True):
            icons = {"video":"🎬","audio":"🎵","foto":"📷",
                     "sticker":"🏷️","documento":"📄","ubicación":"📍"}
            for med in (m.get("media") or []):
                lines.append(f"   [{icons.get(med,'📎')} {med}]")

        last_sender = name

    if opts.get("stats", True):
        total = sum(1 for m in messages if m.get("type") == "msg")
        me    = sum(1 for m in messages if m.get("sender") == "me")
        them  = total - me
        lines += [
            "",
            "─" * 54,
            f"📊 Total: {total}  ·  {my_name}: {me}  ·  {their_name}: {them}",
            "─" * 54,
        ]

    return "\n".join(lines)


# ── GUI ───────────────────────────────────────────────────────────────────────

BG     = "#111b21"
CARD   = "#1a2c34"
BORDER = "#233a44"
GREEN  = "#25d366"
TEXT   = "#e9edef"
MUTED  = "#8696a0"
RED    = "#f87171"
YELLOW = "#fbbf24"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("WA Desktop Extractor")
        self.configure(bg=BG)
        self.geometry("460x680")
        self.resizable(False, True)

        self._result_text = ""
        self._messages    = []
        self._cdp_main    = None
        self._stop_evt    = threading.Event()

        self._build_ui()

    # ── Construcción de UI ────────────────────────────────────────

    def _build_ui(self):
        # Header
        hdr = tk.Frame(self, bg="#075e54", pady=12, padx=16)
        hdr.pack(fill="x")
        tk.Label(hdr, text="💬  WA Desktop Extractor",
                 font=("Segoe UI", 15, "bold"),
                 bg="#075e54", fg="white").pack(side="left")
        tk.Label(hdr, text=" v1.0",
                 font=("Segoe UI", 10),
                 bg="#075e54", fg="#a8e4c8").pack(side="left")

        # Barra de estado
        self._status_bar = tk.Frame(self, bg=CARD, pady=7, padx=12)
        self._status_bar.pack(fill="x")
        self._status_lbl = tk.Label(
            self._status_bar, text="💡  Listo para extraer",
            font=("Segoe UI", 10), bg=CARD, fg=MUTED, anchor="w"
        )
        self._status_lbl.pack(fill="x")

        # Canvas scrollable para el contenido
        outer = tk.Frame(self, bg=BG)
        outer.pack(fill="both", expand=True)

        vscroll = ttk.Scrollbar(outer, orient="vertical")
        vscroll.pack(side="right", fill="y")

        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0,
                           yscrollcommand=vscroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        vscroll.config(command=canvas.yview)

        self._body = tk.Frame(canvas, bg=BG)
        _cid = canvas.create_window((0, 0), window=self._body, anchor="nw")

        def _fit(e):
            canvas.itemconfig(_cid, width=e.width)
        canvas.bind("<Configure>", _fit)
        self._body.bind("<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind_all("<MouseWheel>",
            lambda e: canvas.yview_scroll(int(-1*(e.delta/120)), "units"))

        P = dict(padx=12, pady=3, fill="x")

        # ── Card: ejecutable WhatsApp ──
        self._card("⚙️  WhatsApp Desktop")

        exe_row = tk.Frame(self._body, bg=BG)
        exe_row.pack(**P)
        tk.Label(exe_row, text="Ejecutable:", bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(side="left")
        _found = find_whatsapp_exe() or ""
        _display = "(Microsoft Store — detectado)" if _is_store_path(_found) else (_found or "No encontrado")
        self._exe_var = tk.StringVar(value=_display)
        self._exe_raw = _found   # valor real (puede ser __store__:...)
        tk.Entry(exe_row, textvariable=self._exe_var, bg=CARD, fg=TEXT,
                 insertbackground=TEXT, bd=0, relief="flat",
                 font=("Consolas", 9), width=34).pack(side="left", padx=6, ipady=3)
        tk.Button(exe_row, text="…", bg=CARD, fg=TEXT, bd=0, padx=6,
                  cursor="hand2", font=("Segoe UI", 10),
                  command=self._browse_exe).pack(side="left")

        self._launch_btn = tk.Button(
            self._body,
            text="🚀  Reiniciar WhatsApp con modo debug",
            bg="#0d4f3c", fg=GREEN, font=("Segoe UI", 10, "bold"),
            bd=0, pady=9, cursor="hand2",
            activebackground="#0a3d2e", activeforeground=GREEN,
            command=self._do_launch,
        )
        self._launch_btn.pack(**P)

        self._cdp_ok_lbl = tk.Label(
            self._body, text="", bg=BG, fg=MUTED,
            font=("Segoe UI", 9), anchor="w"
        )
        self._cdp_ok_lbl.pack(**P)

        # ── Card: nombres ──
        self._card("👤  Nombres")
        nrow = tk.Frame(self._body, bg=BG)
        nrow.pack(**P)
        for label, attr, default in [
            ("Tú:", "_my_name",    "Yo"),
            ("Ella/Él:", "_their_name", ""),
        ]:
            col = tk.Frame(nrow, bg=BG)
            col.pack(side="left", expand=True, fill="x", padx=4)
            tk.Label(col, text=label, bg=BG, fg=MUTED,
                     font=("Segoe UI", 10)).pack(anchor="w")
            var = tk.StringVar(value=default)
            setattr(self, attr, var)
            tk.Entry(col, textvariable=var, bg=CARD, fg=TEXT,
                     insertbackground=TEXT, bd=0, relief="flat",
                     font=("Segoe UI", 12)).pack(fill="x", ipady=5)

        # ── Card: opciones ──
        self._card("⚙️  Opciones")
        self._opt_ts      = self._checkbox("📅  Mostrar fechas y horas",   True)
        self._opt_media   = self._checkbox("🎵  Indicar multimedia",        True)
        self._opt_replies = self._checkbox("↩️  Mostrar respuestas citadas", True)
        self._opt_stats   = self._checkbox("📊  Estadísticas al final",     True)

        # ── Card: modo de lectura ──
        self._card("📜  Modo de lectura")
        self._scroll_mode = tk.StringVar(value="auto-down")
        for val, lbl in [
            ("auto-down", "Desde aquí hacia abajo"),
            ("auto-up",   "Desde aquí hacia arriba"),
            ("full",      "Todo el chat (inicio a fin, más lento)"),
        ]:
            r = tk.Frame(self._body, bg=BG)
            r.pack(fill="x", padx=16, pady=1)
            tk.Radiobutton(r, text=lbl, variable=self._scroll_mode, value=val,
                           bg=BG, fg=TEXT, selectcolor=CARD,
                           activebackground=BG, font=("Segoe UI", 10)).pack(anchor="w")

        spd_row = tk.Frame(self._body, bg=BG)
        spd_row.pack(fill="x", padx=12, pady=6)
        tk.Label(spd_row, text="Velocidad:", bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(side="left")
        self._speed = ttk.Combobox(
            spd_row, values=["fast","normal","slow"], state="readonly", width=12
        )
        self._speed.set("normal")
        self._speed.pack(side="left", padx=8)

        # ── Botón extraer ──
        self._extract_btn = tk.Button(
            self._body, text="📋  Extraer Conversación",
            bg=GREEN, fg="#0a2e1a", font=("Segoe UI", 13, "bold"),
            bd=0, pady=12, cursor="hand2",
            activebackground="#1db954", activeforeground="#0a2e1a",
            command=self._do_extract,
        )
        self._extract_btn.pack(padx=12, pady=(8,3), fill="x")

        self._stop_btn = tk.Button(
            self._body, text="⏹️  Detener extracción",
            bg=CARD, fg=MUTED, font=("Segoe UI", 11),
            bd=0, pady=8, cursor="hand2",
            command=self._do_stop,
        )
        # Oculto hasta que empiece la extracción

        # Progress
        self._prog_bar = ttk.Progressbar(
            self._body, mode="indeterminate", length=420
        )
        self._prog_lbl = tk.Label(
            self._body, text="", bg=BG, fg=MUTED,
            font=("Segoe UI", 10), anchor="w"
        )

        # ── Panel de resultados (oculto) ──
        self._results_panel = tk.Frame(self._body, bg=BG)

        self._card("📊  Resultado", parent=self._results_panel)

        self._result_box = scrolledtext.ScrolledText(
            self._results_panel, height=10,
            bg=CARD, fg=TEXT, font=("Cascadia Code", 9),
            bd=0, wrap="word", state="disabled",
            insertbackground=TEXT,
        )
        self._result_box.pack(fill="x", padx=12, pady=(0,4))

        acts = tk.Frame(self._results_panel, bg=BG)
        acts.pack(fill="x", padx=12, pady=4)
        for label, cmd in [
            ("📋  Copiar",       self._do_copy),
            ("💾  Guardar .txt", self._do_save),
            ("🔄  Otra extracción", self._do_reset),
        ]:
            tk.Button(acts, text=label, bg=CARD, fg=TEXT,
                      font=("Segoe UI", 10), bd=0, padx=8, pady=8,
                      cursor="hand2", command=cmd,
                      activebackground=BORDER, activeforeground=TEXT,
                      ).pack(side="left", expand=True, fill="x", padx=2)

        # Botón diagnóstico
        tk.Button(
            self._body, text="🔍  Diagnóstico CDP",
            bg=BG, fg=MUTED, font=("Segoe UI", 9),
            bd=0, pady=4, cursor="hand2",
            command=self._do_diagnose,
        ).pack(pady=(2, 8))

        # Comprobar CDP al arrancar
        self._check_cdp_status()

    # ── Widgets helper ────────────────────────────────────────────

    def _card(self, title, parent=None):
        if parent is None:
            parent = self._body
        f = tk.Frame(parent, bg=CARD)
        f.pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(f, text=title, bg=CARD, fg=MUTED,
                 font=("Segoe UI", 10, "bold"), padx=10, pady=6).pack(anchor="w")
        tk.Frame(f, bg=BORDER, height=1).pack(fill="x")

    def _checkbox(self, label, default=True):
        var = tk.BooleanVar(value=default)
        row = tk.Frame(self._body, bg=BG)
        row.pack(fill="x", padx=20, pady=1)
        tk.Checkbutton(row, text=label, variable=var,
                       bg=BG, fg=TEXT, selectcolor=CARD,
                       activebackground=BG, font=("Segoe UI", 10)
                       ).pack(anchor="w")
        return var

    def _set_status(self, text, color=MUTED):
        self._status_lbl.configure(text=text, fg=color)
        self.update_idletasks()

    # ── Acciones ──────────────────────────────────────────────────

    def _check_cdp_status(self):
        """Muestra si CDP ya está disponible al arrancar."""
        if is_cdp_available():
            self._cdp_ok_lbl.configure(
                text="✅  CDP disponible — WhatsApp ya está en modo debug",
                fg="#4ade80"
            )
        else:
            self._cdp_ok_lbl.configure(
                text="⚠️  CDP no disponible. Usa el botón de arriba para activarlo.",
                fg=YELLOW
            )

    def _browse_exe(self):
        path = filedialog.askopenfilename(
            title="Seleccionar WhatsApp.exe",
            filetypes=[("Ejecutable", "*.exe"), ("Todos", "*.*")]
        )
        if path:
            self._exe_var.set(path)

    def _do_launch(self):
        """
        Activa el modo debug para WhatsApp Desktop (WebView2 / Microsoft Store).

        El método correcto para apps Store (AppContainer) es la clave de registro
        de políticas de WebView2, que se lee ANTES del sandbox:
          HKCU\\Software\\Policies\\Microsoft\\Edge\\WebView2\\AdditionalBrowserArguments
          * = --remote-debugging-port=9222
        """
        # ── Paso 1: escribir clave de registro (funciona con Store) ──
        self._set_status("⏳  Escribiendo clave de registro...", YELLOW)
        ok = enable_webview2_debug_registry()
        if not ok:
            messagebox.showerror(
                "Error de registro",
                "No se pudo escribir la clave de registro.\n"
                "Intenta ejecutar el extractor como Administrador."
            )
            return

        # ── Paso 2: cerrar WhatsApp ──
        if is_whatsapp_running():
            if not messagebox.askyesno(
                "Activar modo debug",
                "✅  Clave de registro guardada.\n\n"
                "Ahora hay que cerrar y volver a abrir WhatsApp\n"
                "para que tome efecto.\n\n"
                "¿Cerrar WhatsApp ahora?"
            ):
                self._set_status("👆  Cierra WhatsApp manualmente y vuelve a abrirlo", YELLOW)
                return
            self._set_status("⏳  Cerrando WhatsApp...", YELLOW)
            kill_whatsapp()

        # ── Paso 3: intentar relanzar (solo versión classic, no Store) ──
        exe_raw = getattr(self, "_exe_raw", "")
        displayed = self._exe_var.get().strip()
        if displayed and not displayed.startswith("(") and not _is_store_path(displayed):
            exe_raw = displayed

        relaunched = False
        if exe_raw and not _is_store_path(exe_raw):
            try:
                env = os.environ.copy()
                env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={CDP_PORT} --remote-allow-origins=*"
                subprocess.Popen(
                    [exe_raw], env=env,
                    creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                )
                relaunched = True
            except Exception:
                pass

        # Para versión Store, el usuario abre WhatsApp manualmente
        if not relaunched:
            self._set_status("👆  Abre WhatsApp manualmente para continuar", YELLOW)
            messagebox.showinfo(
                "Abre WhatsApp",
                "✅  Configuración aplicada.\n\n"
                "Abre WhatsApp desde el menú de Inicio\n"
                "o la barra de tareas.\n\n"
                "Cuando cargue, vuelve aquí y pulsa\n"
                "📋  Extraer Conversación.\n\n"
                "No necesitas repetir este paso la próxima vez."
            )

        # Esperar en segundo plano a que CDP esté disponible
        def _wait():
            ok = wait_for_cdp(
                timeout=90,
                status_cb=lambda s: self.after(0, self._set_status, f"⏳  {s}", YELLOW)
            )
            if ok:
                self.after(0, self._set_status,
                           "✅  Conectado. Abre un chat y pulsa Extraer.", "#4ade80")
                self.after(0, self._cdp_ok_lbl.configure,
                           {"text": "✅  CDP disponible — WhatsApp en modo debug", "fg": "#4ade80"})
            else:
                self.after(0, self._set_status,
                           "⏳  Esperando WhatsApp... Ábrelo cuando estés listo.", YELLOW)

        threading.Thread(target=_wait, daemon=True).start()

    def _get_opts(self):
        return {
            "my_name":    self._my_name.get().strip()    or "Yo",
            "their_name": self._their_name.get().strip() or "Ella",
            "timestamps": self._opt_ts.get(),
            "media":      self._opt_media.get(),
            "replies":    self._opt_replies.get(),
            "stats":      self._opt_stats.get(),
        }

    def _do_extract(self):
        if not is_cdp_available():
            messagebox.showwarning(
                "CDP no disponible",
                "WhatsApp Desktop no está en modo debug.\n\n"
                "Haz clic en '🚀 Reiniciar WhatsApp con modo debug' primero,\n"
                "espera a que inicie y luego vuelve a intentar."
            )
            return

        self._extract_btn.configure(state="disabled")
        self._stop_btn.pack(padx=12, pady=(0,4), fill="x")
        self._prog_bar.pack(padx=12, fill="x")
        self._prog_lbl.pack(padx=12, anchor="w")
        self._prog_bar.start(12)
        self._results_panel.pack_forget()
        self._set_status("⏳  Conectando...", YELLOW)
        self._stop_evt.clear()

        opts       = self._get_opts()
        scroll_mode = self._scroll_mode.get()
        speed_ms   = {"fast": 150, "normal": 250, "slow": 500}.get(self._speed.get(), 250)

        def _run():
            try:
                page = get_wa_page()
                if not page:
                    self.after(0, self._on_error,
                        "No se pudo obtener la página de WhatsApp via CDP.\n\n"
                        "Asegúrate de que WhatsApp esté abierto y en modo debug.")
                    return

                ws_url = page["webSocketDebuggerUrl"]
                self.after(0, self._set_status, "⏳  Inyectando extractor JS...", YELLOW)

                # Conexión principal (larga — espera el resultado de la extracción)
                cdp_main = CDPSession(ws_url, timeout=None)  # sin límite — el JS controla cuándo termina
                self._cdp_main = cdp_main

                self.after(0, self._set_status, "⏳  Inyectando helpers JS...", YELLOW)

                # 1. Inyectar helpers (síncrono, < 10 ms)
                setup_res = cdp_main.eval(WA_SETUP_JS)
                if setup_res != 'OK':
                    self.after(0, self._on_error,
                               f"Error al inicializar helpers JS: {setup_res}")
                    return

                # 2. Localizar el scroller del chat
                init_res = cdp_main.eval(WA_INIT_JS)
                if isinstance(init_res, dict) and init_res.get('error'):
                    self.after(0, self._on_error, init_res['error'])
                    return

                self.after(0, self._set_status, "⏳  Extrayendo mensajes...", YELLOW)

                all_msgs = []
                seen     = set()
                delay    = speed_ms / 1000.0

                def _append_batch(batch):
                    """Agrega mensajes nuevos al final (scroll hacia abajo)."""
                    if not isinstance(batch, list):
                        return
                    for m in batch:
                        k = m.get('_key', '')
                        if k and k not in seen:
                            seen.add(k)
                            all_msgs.append(m)
                    _upd_count()

                def _prepend_batch(batch):
                    """Inserta mensajes nuevos al inicio (scroll hacia arriba)."""
                    if not isinstance(batch, list):
                        return
                    new_msgs = []
                    for m in batch:
                        k = m.get('_key', '')
                        if k and k not in seen:
                            seen.add(k)
                            new_msgs.append(m)
                    if new_msgs:
                        all_msgs[:0] = new_msgs
                    _upd_count()

                def _upd_count():
                    count = sum(1 for m in all_msgs if m.get('type') == 'msg')
                    self.after(0, self._prog_lbl.configure,
                               {"text": f"  {count} mensajes recolectados"})

                # 3. Loop de extracción según modo
                if scroll_mode == 'auto-down':
                    while not self._stop_evt.is_set():
                        _append_batch(cdp_main.eval(WA_READ_JS))
                        r = cdp_main.eval(WA_SCROLL_JS.format(direction=1))
                        if isinstance(r, dict) and r.get('done'):
                            break
                        time.sleep(delay)
                    _append_batch(cdp_main.eval(WA_READ_JS))

                elif scroll_mode == 'auto-up':
                    while not self._stop_evt.is_set():
                        _prepend_batch(cdp_main.eval(WA_READ_JS))
                        r = cdp_main.eval(WA_SCROLL_JS.format(direction=-1))
                        if isinstance(r, dict) and r.get('done'):
                            break
                        time.sleep(delay)
                    _prepend_batch(cdp_main.eval(WA_READ_JS))

                else:  # 'full': subir hasta el inicio, luego bajar leyendo todo
                    self.after(0, self._prog_lbl.configure,
                               {"text": "  Subiendo al inicio del chat..."})
                    while not self._stop_evt.is_set():
                        r = cdp_main.eval(WA_SCROLL_JS.format(direction=-1))
                        if isinstance(r, dict) and r.get('done'):
                            break
                        time.sleep(0.08)
                    # Bajar leyendo
                    while not self._stop_evt.is_set():
                        _append_batch(cdp_main.eval(WA_READ_JS))
                        r = cdp_main.eval(WA_SCROLL_JS.format(direction=1))
                        if isinstance(r, dict) and r.get('done'):
                            break
                        time.sleep(delay)
                    _append_batch(cdp_main.eval(WA_READ_JS))

                cdp_main.close()
                self._cdp_main = None

                # Limpiar claves internas
                for m in all_msgs:
                    m.pop('_key', None)
                    m.pop('_top', None)

                if not all_msgs:
                    self.after(0, self._on_error, "No se encontraron mensajes.")
                    return

                self.after(0, self._on_success, all_msgs, opts)

            except Exception as exc:
                import traceback as tb
                self.after(0, self._on_error,
                           f"Error inesperado:\n{exc}\n\n{tb.format_exc()}")

        threading.Thread(target=_run, daemon=True).start()

    def _do_stop(self):
        self._stop_evt.set()
        if self._cdp_main:
            try:
                self._cdp_main.eval("window.__waExtractAbort = true;")
            except Exception:
                pass
        self._set_status("⏸️  Extracción detenida", YELLOW)
        self._reset_controls()

    def _on_error(self, msg):
        short = msg.split("\n")[0]
        self._set_status(f"❌  {short}", RED)
        messagebox.showerror("Error en la extracción", msg)
        self._reset_controls()

    def _on_success(self, messages, opts):
        self._messages    = messages
        self._result_text = format_conversation(messages, opts)

        count = sum(1 for m in messages if m.get("type") == "msg")
        self._set_status(f"✅  {count} mensajes extraídos", "#4ade80")

        self._result_box.configure(state="normal")
        self._result_box.delete("1.0", "end")
        self._result_box.insert("end", self._result_text)
        self._result_box.configure(state="disabled")

        self._results_panel.pack(fill="x", padx=0, pady=4)
        self._reset_controls()

    def _reset_controls(self):
        self._extract_btn.configure(state="normal")
        self._stop_btn.pack_forget()
        self._prog_bar.stop()
        self._prog_bar.pack_forget()
        self._prog_lbl.pack_forget()

    def _do_reset(self):
        self._results_panel.pack_forget()
        self._result_text = ""
        self._messages    = []
        self._set_status("💡  Listo para extraer", MUTED)

    def _do_copy(self):
        if self._result_text:
            pyperclip.copy(self._result_text)
            self._set_status("✅  Copiado al portapapeles", "#4ade80")

    def _do_save(self):
        if not self._result_text:
            return
        their = self._their_name.get().strip() or "chat"
        date  = datetime.now().strftime("%Y-%m-%d")
        fname = filedialog.asksaveasfilename(
            defaultextension=".txt",
            initialfile=f"wa-{their}-{date}.txt",
            filetypes=[("Texto plano", "*.txt"), ("Todos", "*.*")],
        )
        if fname:
            Path(fname).write_text(self._result_text, encoding="utf-8")
            self._set_status(f"✅  Guardado: {Path(fname).name}", "#4ade80")

    def _do_diagnose(self):
        """Muestra info CDP para debugging."""
        if not is_cdp_available():
            messagebox.showinfo(
                "Diagnóstico CDP",
                f"CDP NO disponible en puerto {CDP_PORT}.\n\n"
                "Usa el botón 🚀 para reiniciar WhatsApp con modo debug.",
            )
            return
        try:
            r = requests.get(f"{CDP_BASE}/json/list", timeout=5)
            pages = r.json()
            info  = f"CDP OK  ·  Puerto {CDP_PORT}\n\n"
            info += f"Páginas encontradas: {len(pages)}\n"
            for i, p in enumerate(pages, 1):
                info += (
                    f"\n[{i}] tipo={p.get('type','')}  "
                    f"ws={'Sí' if p.get('webSocketDebuggerUrl') else 'No'}\n"
                    f"    Título: {p.get('title','')[:60]}\n"
                    f"    URL:    {p.get('url','')[:70]}\n"
                )
            messagebox.showinfo("Diagnóstico CDP", info)
        except Exception as e:
            messagebox.showerror("Diagnóstico CDP", f"Error al consultar CDP:\n{e}")


# ── Punto de entrada ──────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = App()
    app.mainloop()
