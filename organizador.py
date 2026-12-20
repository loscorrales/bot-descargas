"""
Conexión opcional con «organizador-medios», que vive en su propio contenedor.

El bot le pregunta si ya tienes algo y si cabe, y le pide que le diga cuándo está listo en la biblioteca.
Si el organizador no contesta, el bot sigue funcionando como si no existiera.

La clave se crea aquí, se guarda solo en la carpeta de configuración y se acepta una vez en el organizador.
"""

import json
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import urlparse

import requests

import config as C
from utilidades import Aviso, es_serie

log = logging.getLogger("bot.organizador")
ESPERA_FICHA = 90 * 60       # si en este tiempo no lo ha ordenado, se avisa solo de que ha terminado
CADUCIDAD = 14 * 24 * 3600


def direccion(texto):
    """'192.168.1.10:8765' → 'http://192.168.1.10:8765'. Solo host y puerto."""
    texto = (texto or "").strip().rstrip("/")
    u = urlparse(texto if re.match(r"https?://", texto) else "http://" + texto)
    if "://" in texto and not texto.startswith("http") or u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise Aviso("No entiendo esa dirección. Ejemplo: <code>/conectar 192.168.1.10:8765</code>")
    return f"{u.scheme}://{u.netloc}"


class Organizador:
    def __init__(self, ruta):
        self.ruta, self._lock = ruta, threading.RLock()
        self.url = self.clave = ""
        self.conectado, self.esperando, self.recibidos, self.chat = False, {}, [], None
        try:
            with open(ruta, encoding="utf-8") as f:
                d = json.load(f)
            self.url, self.clave, self.conectado = d["url"], d["clave"], bool(d["conectado"])
            self.esperando, self.chat = dict(d["esperando"]), d.get("chat")
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("No se pudo leer %s (%s); empiezo de cero", ruta, type(e).__name__)

    def _guardar(self):
        with self._lock:
            os.makedirs(os.path.dirname(self.ruta), exist_ok=True)
            tmp = self.ruta + ".tmp"
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump({"url": self.url, "clave": self.clave, "conectado": self.conectado,
                           "esperando": self.esperando, "chat": self.chat}, f, ensure_ascii=False)
            os.replace(tmp, self.ruta)

    def _pedir(self, orden, datos=None, espera=8):
        s = requests.Session()
        s.headers["Authorization"] = f"Bearer {self.clave}"
        try:
            r = s.post(f"{self.url}/api/bot/{orden}", json=datos or {}, timeout=espera, allow_redirects=False)
        except requests.RequestException:
            raise Aviso("El organizador no contesta.") from None
        try:
            d = r.json()
        except ValueError:
            d = {}
        if r.status_code != 200 or not isinstance(d, dict):
            raise Aviso((d.get("error") if isinstance(d, dict) else "") or "En esa dirección no responde el organizador.")
        return d

    # ---- conectar ------------------------------------------------------------
    def emparejar(self, url, chat=None):
        """Pide permiso. Devuelve el código que hay que comparar, o "" si ya estaba permitido."""
        with self._lock:
            url = direccion(url)
            if url != self.url or not self.clave:
                self.url, self.clave, self.conectado = url, secrets.token_urlsafe(32), False
            self.chat = chat or self.chat
            self._guardar()
        d = self._pedir("emparejar", {"clave": self.clave, "nombre": "Bot de Telegram"})
        if d.get("conectado"):
            self.conectado = True
            self._guardar()
            return ""
        self.conectado = False
        self._guardar()
        return str(d.get("codigo") or "")

    def comprobar(self):
        """¿Ya me han dado permiso?"""
        try:
            self._pedir("hola")
        except Aviso:
            return False
        if not self.conectado:
            self.conectado = True
            self._guardar()
        return True

    def desconectar(self):
        with self._lock:
            self.url = self.clave = ""
            self.conectado, self.esperando = False, {}
            self._guardar()

    # ---- preguntar -------------------------------------------------------------
    def consultar(self, op):
        """{tengo: [textos], hueco: bytes o None, disco} o None si no se puede saber."""
        if not self.conectado or not op.get("nombre"):
            return None
        try:
            return self._pedir("consultar", {"nombre": op["nombre"], "tmdb": op.get("tmdb"),
                                             "serie": es_serie(op["nombre"], op.get("categoria"))})
        except Aviso as e:
            log.info("%s", e)
            return None

    def quitar(self, id_):
        return self._pedir("quitar", {"id": id_}, espera=40).get("texto") or "Hecho."

    def boton(self, id_):
        """Un botón de un aviso del organizador. (qué decir, si ya está resuelto)."""
        r = self._pedir("boton", {"id": id_}, espera=60)
        return r.get("texto") or "Hecho.", bool(r.get("final", True))

    def avisos(self, cambiar=None):
        return self._pedir("avisos", {"cambiar": cambiar}).get("avisos") or []

    # ---- saber cuándo está listo --------------------------------------------------
    def seguir(self, nombre, chat):
        if not self.conectado or chat is None:
            return
        try:
            if self._pedir("seguir", {"nombre": nombre}).get("sigue"):
                with self._lock:
                    self.esperando[nombre] = {"chat": chat, "desde": time.time(), "fin": 0, "texto": ""}
                    self._guardar()
        except Aviso as e:
            log.info("%s", e)

    def terminada(self, nombre, texto):
        """Ha acabado de bajar. True si ya avisará el organizador cuando la ordene."""
        with self._lock:
            e = self.esperando.get(nombre)
            if not e or not self.conectado:
                return False
            e.update(fin=time.time(), texto=texto)
            self._guardar()
            return True

    def novedades(self, ahora=None):
        """[(chat, aviso)] que hay que mandar. Cada aviso: texto, foto, imagen, otras."""
        ahora = ahora or time.time()
        salida = []
        with self._lock:
            if not self.conectado:                    # también lo que eliges recibir por aquí, no solo lo pedido
                return []
            try:
                listos = self._pedir("novedades", {"recibidos": self.recibidos}).get("listos") or []
                nuevos = [x for x in listos if x.get("id") not in self.recibidos]
                self.recibidos = [x.get("id") for x in listos]
            except Aviso as e:
                log.info("%s", e)
                nuevos = []
            for x in nuevos:
                e = self.esperando.get(x.get("nombre"))
                if x.get("callar"):                    # el organizador lo avisa por su bot: aquí no se manda nada
                    if e:
                        e["fin"], e["visto"] = e["fin"] or ahora, True
                    continue
                if e or self.chat:
                    salida.append((e["chat"] if e else self.chat, x))
                if e:
                    e["fin"], e["visto"] = e["fin"] or ahora, True
            for n, e in list(self.esperando.items()):
                if e["fin"] and not e.get("visto") and ahora - e["fin"] > ESPERA_FICHA:
                    salida.append((e["chat"], {"texto": e["texto"], "otras": []}))
                    del self.esperando[n]
                elif ahora - e["desde"] > CADUCIDAD or e.get("visto") and ahora - e["fin"] > 3600:
                    del self.esperando[n]
            self._guardar()
        return salida


_organizador = None


def global_():
    global _organizador
    if _organizador is None:
        _organizador = Organizador(os.path.join(C.RUTA_CONFIG, "organizador.json"))
    return _organizador


# ---- frases para los mensajes ------------------------------------------------------
def ya_tienes(info):
    return "📚 Ya tienes: " + "; ".join(info["tengo"]) if info and info.get("tengo") else ""


def no_cabe(info, tamaño):
    return bool(info and info.get("hueco") is not None and tamaño and float(tamaño) > info["hueco"])


def pregunta_antes(op):
    """Para una descarga directa: lo que hay que preguntar antes de bajarla, o "" si no hace falta."""
    info = global_().consultar(op)
    frases = [ya_tienes(info)] if ya_tienes(info) else []
    if no_cabe(info, op.get("tamaño")):
        frases.append(f"💾 No cabe en {info['disco']}: ahora mismo hay sitio para {info['hueco'] / 1024 ** 3:.0f} GB.")
    return "\n".join(frases)


def apuntar(ops):
    """Marca las versiones que no caben y devuelve la frase con lo que ya tienes."""
    info = global_().consultar(ops[0]) if ops else None
    for o in ops if info else ():
        if no_cabe(info, o.get("tamaño")):
            o["etiqueta"] = "🚫 No cabe · " + o["etiqueta"]
    return ya_tienes(info)
