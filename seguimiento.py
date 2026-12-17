"""
Seguimiento de las tareas que el bot crea en Download Station, para avisar al terminar.
Se guarda en un JSON en la carpeta de configuración, así sobrevive a los reinicios.
"""

import contextvars
import json
import logging
import os
import threading
import time

import config as C
from utilidades import tam

log = logging.getLogger("bot.seguimiento")

# Chat de Telegram que ha pedido la descarga en curso (lo fija el bot antes de cada acción).
chat_actual = contextvars.ContextVar("chat_actual", default=None)

# Lo que se ha mandado a bajar en la acción en curso, para enseñar el avance en ese mismo mensaje.
apuntes = contextvars.ContextVar("apuntes", default=None)

CADUCIDAD = 14 * 24 * 3600   # se deja de seguir una tarea a las dos semanas


class Seguimiento:
    def __init__(self, ruta):
        self.ruta = ruta
        self._lock = threading.Lock()
        self.pendientes = []
        try:
            with open(ruta, encoding="utf-8") as f:
                self.pendientes = json.load(f)
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("No se pudo leer %s (%s); empiezo de cero", ruta, e)

    def _guardar(self):
        try:
            os.makedirs(os.path.dirname(self.ruta), exist_ok=True)
            tmp = self.ruta + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.pendientes, f, ensure_ascii=False)
            os.replace(tmp, self.ruta)
        except OSError as e:
            log.warning("No se pudo guardar el seguimiento (%s)", e)

    def añadir(self, chat_id, ids, titulo):
        if chat_id is None:
            return
        with self._lock:
            self.pendientes.append({"chat": chat_id, "ids": list(ids or []), "titulo": titulo,
                                    "desde": time.time()})
            self._guardar()
        if apuntes.get() is not None:
            apuntes.get().append(titulo)

    def poner_mensaje(self, titulos, chat, mensaje, texto, foto):
        """El mensaje en el que se irá viendo cuánto lleva. Solo si es una descarga suelta."""
        if len(titulos) != 1 or not mensaje:
            return
        with self._lock:
            for p in reversed(self.pendientes):
                if p["titulo"] == titulos[0] and p["chat"] == chat:
                    p["mensaje"] = {"id": mensaje, "texto": texto, "foto": bool(foto), "puesto": ""}
                    self._guardar()
                    return

    def avances(self, tareas, sigue=lambda titulo: False):
        """[(chat, mensaje, texto nuevo)] de las que han cambiado desde la última vez."""
        por_id, salida = {t["id"]: t for t in tareas}, []
        with self._lock:
            for p in self.pendientes:
                m = p.get("mensaje")
                suyas = [por_id[i] for i in p["ids"] if i in por_id]
                if not m or not suyas:
                    continue
                linea = barra(sum(t["bajado"] for t in suyas), sum(t["tamaño"] for t in suyas),
                              sum(t["velocidad"] for t in suyas), {t["estado"] for t in suyas})
                if linea.startswith("✅") and sigue(p["titulo"]):
                    linea += ". Ordenándolo…"
                if linea and linea != m["puesto"]:
                    m["puesto"] = linea
                    salida.append((p["chat"], dict(m), m["texto"] + "\n\n" + linea))
        return salida

    def revisar(self, tareas, ahora=None, callar=lambda titulo, texto: False):
        """
        Compara con la lista de tareas de Download Station.
        Devuelve [(chat_id, texto)] con los avisos que hay que mandar.
        """
        ahora = ahora or time.time()
        por_id = {t["id"]: t for t in tareas}
        por_titulo = {t["titulo"]: t for t in tareas}
        avisos, quedan = [], []
        with self._lock:
            for p in self.pendientes:
                encontradas = [por_id[i] for i in p["ids"] if i in por_id]
                if not encontradas and p["titulo"] in por_titulo:
                    encontradas = [por_titulo[p["titulo"]]]
                    p["ids"] = [encontradas[0]["id"]]      # a partir de ahora, por id
                estados = {t["estado"] for t in encontradas}
                if encontradas and estados <= TERMINADO_O_ERROR:
                    if "error" in estados:
                        avisos.append((p["chat"], f"⚠️ Download Station marca con error: {p['titulo']}"))
                    else:
                        total = sum(t["tamaño"] for t in encontradas)
                        texto = f"✅ Descarga terminada: {p['titulo']} ({tam(total)})"
                        if not callar(p["titulo"], texto):      # avisará el organizador, ya en la biblioteca
                            avisos.append((p["chat"], texto))
                    continue
                if ahora - p["desde"] > CADUCIDAD:
                    continue
                quedan.append(p)
            if len(quedan) != len(self.pendientes):
                self.pendientes = quedan
                self._guardar()
            else:
                self.pendientes = quedan
        return avisos


def barra(bajado, total, velocidad, estados):
    if not total:
        return ""
    if estados <= {"finished", "seeding"}:
        return "✅ Descargado"
    if "error" in estados:
        return "⚠️ Con error en Download Station"
    if "paused" in estados:
        return f"⏸ En pausa · {100 * bajado // total} %"
    parte, resto = bajado / total, ""
    if velocidad > 0:
        minutos = (total - bajado) / velocidad / 60
        resto = f" · quedan {minutos:.0f} min" if 1 <= minutos < 120 else f" · quedan {minutos / 60:.0f} h" if minutos >= 120 else " · casi está"
    llenos = round(parte * 10)
    return f"⬇️ {'▓' * llenos}{'░' * (10 - llenos)} {100 * parte:.0f} %{resto}"


TERMINADO_O_ERROR = {"finished", "seeding", "error"}

_seguimiento = None


def global_():
    global _seguimiento
    if _seguimiento is None:
        _seguimiento = Seguimiento(os.path.join(C.RUTA_CONFIG, "seguimiento.json"))
    return _seguimiento
