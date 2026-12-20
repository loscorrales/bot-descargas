"""La conexión con organizador-medios, con respuestas simuladas."""

import asyncio
import os
import types

import pytest
from conftest import Respuesta
from test_bot import Mensaje, contexto, update_de
from test_unit3d import DUNE, rutas_api


@pytest.fixture
def org(cfg, http, monkeypatch):
    import organizador
    monkeypatch.setattr(cfg, "PERMITIDOS", {111})
    monkeypatch.setattr(cfg, "USUARIOS", {111})
    o = organizador.Organizador(os.path.join(cfg.RUTA_CONFIG, "organizador.json"))
    monkeypatch.setattr(organizador, "_organizador", o)
    o.falso = {"emparejar": {"conectado": False, "codigo": "123456"}, "hola": {"ok": True}, "seguir": {"sigue": True}, "novedades": {"listos": []},
               "consultar": {"tengo": ["1080p · 8 GB · Datos"], "hueco": 65 * 1024 ** 3, "disco": "Datos"}}
    tracker = rutas_api(DUNE[:3])

    def rutas(m, u, kw):
        if "/api/bot/" in u:
            r = o.falso.get(u.rsplit("/", 1)[1])
            return Respuesta(401, json_={"error": "no"}) if r is None else Respuesta(json_=r)
        if "/api/torrents/1" in u:
            return Respuesta(json_=DUNE[0])
        return tracker(m, u, kw)
    http.rutas = rutas
    return o


def conectar(o):
    assert o.emparejar("192.168.1.10:8765", 111) == "123456" and o.comprobar()


def test_direcciones():
    from organizador import direccion
    from utilidades import Aviso
    assert direccion("nas:8765/") == "http://nas:8765" and direccion("https://a.b/ruta") == "https://a.b"
    for mala in ("", "file:///etc/passwd", "http://u:p@nas"):
        with pytest.raises(Aviso):
            direccion(mala)


def test_la_clave_solo_va_al_organizador_y_no_se_lee_desde_fuera(org, http, cfg):
    import unit3d
    conectar(org)
    assert len(org.clave) >= 40 and os.stat(org.ruta).st_mode & 0o077 == 0
    unit3d.buscar("Dune")
    for x in http.llamadas:
        assert (org.clave in str(x)) == x["url"].startswith("http://192.168.1.10:8765/api/bot/")
        assert "/api/bot/" not in x["url"] or x["allow_redirects"] is False
    import organizador
    assert organizador.Organizador(org.ruta).conectado


def test_sin_organizador_todo_sigue_igual(org, http, monkeypatch):
    import analisis
    monkeypatch.setattr(analisis, "ejecutar", lambda op: "bajando")
    assert analisis.analizar("https://tracker.example/torrents/1")[0] == "hecho"
    assert not any("/api/bot/" in x["url"] for x in http.llamadas)
    conectar(org)
    org.falso.pop("consultar")                                        # conectado, pero no contesta
    assert analisis.analizar("https://tracker.example/torrents/1")[0] == "hecho"


def test_pregunta_si_ya_la_tienes_y_marca_lo_que_no_cabe(org, monkeypatch):
    import analisis
    conectar(org)
    monkeypatch.setattr(analisis, "ejecutar", lambda op: pytest.fail("no debía bajarla sin preguntar"))
    r = analisis.analizar("https://tracker.example/torrents/1")
    assert r[0] == "elegir" and "Ya tienes: 1080p" in r[1] and len(r[2]) == 1
    _, pregunta, ops, _ = analisis.analizar("https://tracker.example/torrents/similar/1.693134")
    assert "Ya tienes" in pregunta and [o["etiqueta"].startswith("🚫") for o in ops] == [True, False, False]


def test_avisa_el_organizador_y_si_no_el_bot(org):
    conectar(org)
    org.seguir("Dune.mkv", 222)
    assert org.terminada("Dune.mkv", "✅ Descarga terminada") and not org.terminada("otra", "x")
    fin = org.esperando["Dune.mkv"]["fin"]
    assert org.novedades(fin + 60) == []
    org.falso["novedades"] = {"listos": [{"id": "a", "nombre": "Dune.mkv", "texto": "lista", "foto": "", "imagen": "", "otras": []}]}
    assert [(c, x["texto"]) for c, x in org.novedades(fin + 90)] == [(222, "lista")]
    assert org.novedades(fin + 120) == [] and not org.novedades(fin + 9999) and not org.esperando
    org.falso["novedades"] = {"listos": []}
    org.seguir("Rara.mkv", 222)
    org.terminada("Rara.mkv", "✅ Descarga terminada: Rara")
    assert org.novedades(org.esperando["Rara.mkv"]["fin"] + 6000)[0][1]["texto"].endswith("Rara")


def test_conectar_solo_en_privado(org):
    import bot
    msg = Mensaje()
    asyncio.run(bot.cmd_conectar(update_de(msg), contexto(["nas:8765"])))
    assert "123456" in msg.enviados[0][1]
    import config as C
    C.PERMITIDOS.add(-100)
    otro = Mensaje(chat_id=-100)
    asyncio.run(bot.cmd_conectar(update_de(otro, chat_id=-100, tipo="supergroup"), contexto(["otro:1"])))
    assert "privado" in otro.enviados[0][1] and org.url == "http://nas:8765"


def test_se_conecta_solo_con_la_variable(org, cfg, monkeypatch):
    import bot
    monkeypatch.setattr(cfg, "ORGANIZADOR_URL", "http://nas:8765")
    enviados = []

    async def send_message(chat, texto, **kw):
        enviados.append((chat, texto))
    c = types.SimpleNamespace(bot_data={}, bot=types.SimpleNamespace(send_message=send_message))
    hola = org.falso.pop("hola")
    for _ in range(3):
        asyncio.run(bot.revisar_organizador(c))
    assert len(enviados) == 1 and "123456" in enviados[0][1] and enviados[0][0] == 111
    org.falso["hola"] = hola
    asyncio.run(bot.revisar_organizador(c))
    assert org.conectado and "Conectado" in enviados[-1][1]


def test_avance_en_el_mismo_mensaje(tmp_path):
    from seguimiento import Seguimiento, apuntes
    s = Seguimiento(str(tmp_path / "s.json"))
    apuntes.set([])
    s.añadir(1, ["d1"], "Dune")
    s.poner_mensaje(apuntes.get(), 1, 50, "ficha", True)
    t = {"id": "d1", "titulo": "Dune", "tamaño": 1000, "bajado": 640, "velocidad": 1, "estado": "downloading"}
    (chat, m, texto), = s.avances([t])
    assert (chat, m["id"], m["foto"]) == (1, 50, True) and "64 %" in texto and "quedan 6 min" in texto and texto.startswith("ficha")
    assert s.avances([t]) == []                                        # si no cambia, no se edita
    t.update(bajado=1000, estado="seeding")
    assert "Ordenándolo" in s.avances([t], lambda n: True)[0][2]
    assert s.revisar([t], callar=lambda n, x: True) == [] and not s.pendientes
    apuntes.set(None)


def test_tambien_sigue_lo_de_la_carpeta_vigilada(org, http):
    import destinos
    import seguimiento
    conectar(org)
    ficha = seguimiento.chat_actual.set(111)
    destinos.guardar_torrent(b"d4:infodee", "Dune.2024.mkv.torrent")
    seguimiento.chat_actual.reset(ficha)
    assert org.esperando["Dune.2024.mkv"]["chat"] == 111


def test_avisos_elegidos_por_aqui_con_botones(org):
    import bot
    conectar(org)
    org.chat = 111
    org.falso["novedades"] = {"listos": [{"id": "z", "nombre": "", "texto": "⚠️ Parado", "foto": "", "imagen": "", "otras": [],
                                          "botones": [{"id": "b1", "texto": "▶️ Reanudar"}, {"id": "b2", "texto": "Dejarlo"}]}]}
    lista = org.novedades()                                     # sin haber pedido nada, también llega
    assert [(c, x["texto"]) for c, x in lista] == [(111, "⚠️ Parado")]
    enviados = []

    class Bot:
        async def send_message(self, chat, texto, **kw):
            enviados.append((chat, texto, kw["reply_markup"]))
    asyncio.run(bot.enviar_novedad(Bot(), 111, lista[0][1]))
    teclas = [f[0] for f in enviados[0][2].a[0]]
    assert [(t.a[0], t.k["callback_data"]) for t in teclas] == [("▶️ Reanudar", "org|boton|b1"), ("Dejarlo", "org|boton|b2")]
    org.falso["boton"] = {"texto": "▶️ Reanudado.", "final": True}
    assert org.boton("b1") == ("▶️ Reanudado.", True)


def test_si_el_organizador_lo_avisa_por_su_bot_aqui_nada(org):
    conectar(org)
    org.seguir("Dune.mkv", 222)
    assert org.terminada("Dune.mkv", "✅ Descarga terminada")
    fin = org.esperando["Dune.mkv"]["fin"]
    org.falso["novedades"] = {"listos": [{"id": "c", "nombre": "Dune.mkv", "callar": True, "texto": "", "otras": []}]}
    assert org.novedades(fin + 10) == []
    assert org.novedades(fin + 99999) == [] and not org.esperando             # tampoco el aviso de repuesto
