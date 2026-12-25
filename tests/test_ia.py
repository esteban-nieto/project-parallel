"""
Pruebas del servicio de IA: análisis, extracción de campos, caché, estadísticas y las heurísticas de respaldo.
Gemini y MongoDB se reemplazan por dobles en memoria.
"""
import json
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("motor")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from conftest import SECRETO_PRUEBAS, ColeccionFalsa, cabeceras, cargar_servicio, crear_token, datos  # noqa: E402

genai_falso = types.ModuleType("google.generativeai")
genai_falso.configure = lambda **kwargs: None
genai_falso.list_models = lambda: []
genai_falso.GenerativeModel = None
google_falso = types.ModuleType("google")
google_falso.generativeai = genai_falso

ia = cargar_servicio(
    "ia",
    {"SECRETO_JWT": SECRETO_PRUEBAS, "URL_MONGODB": "mongodb://localhost:27017", "CLAVE_API_GEMINI": ""},
    modulos_falsos={"google": google_falso, "google.generativeai": genai_falso},
)

RESPUESTA_ANALISIS = {
    "texto_corregido": "Paciente Juan Pérez de 30 años con cefalea.",
    "paciente": "Juan Pérez",
    "edad": 30,
    "motivo": "Cefalea",
    "diagnostico": "Cefalea tensional",
    "tratamiento": "Analgesia",
}


class ModeloGeminiFalso:
    def __init__(self, nombre, salida):
        self.nombre = nombre
        self.salida = salida

    def generate_content(self, prompt, generation_config=None):
        if isinstance(self.salida, Exception):
            raise self.salida
        return types.SimpleNamespace(text=self.salida)


@pytest.fixture
def gemini(monkeypatch):
    estado = {"salida": json.dumps(RESPUESTA_ANALISIS), "llamadas": 0}

    def fabrica(nombre):
        estado["llamadas"] += 1
        return ModeloGeminiFalso(nombre, estado["salida"])

    monkeypatch.setattr(ia.genai, "GenerativeModel", fabrica)
    return estado


@pytest.fixture
def cache(monkeypatch):
    falsa = ColeccionFalsa()
    monkeypatch.setattr(ia, "coleccion_cache_ia", falsa)
    return falsa


@pytest.fixture
def logs(monkeypatch):
    falsa = ColeccionFalsa()
    monkeypatch.setattr(ia, "coleccion_logs_ia", falsa)
    return falsa


@pytest.fixture
def client(gemini, cache, logs, monkeypatch):
    monkeypatch.setattr(ia, "bd", types.SimpleNamespace(command=AsyncMock(return_value={"ok": 1})))
    with TestClient(ia.app) as c:
        yield c


@pytest.fixture
def token():
    return crear_token(sub="7")


TEXTO = "Paciente Juan Perez, edad 30, motivo dolor de cabeza desde ayer."


def analizar(client, token, texto=TEXTO, usar_cache=True):
    return client.post(
        "/api/v1/ia/analizar",
        headers=cabeceras(token),
        json={"texto": texto, "usar_cache": usar_cache},
    )


def test_salud(client):
    assert client.get("/salud").status_code == 200


def test_analizar_sin_token(client):
    assert analizar(client, "").status_code == 401


def test_analizar_rechaza_token_de_refresco(client):
    assert analizar(client, crear_token(sub="7", tipo="refresco")).status_code == 401


def test_analizar_devuelve_campos(client, token):
    r = analizar(client, token, usar_cache=False)
    assert r.status_code == 200, r.text
    cuerpo = datos(r)
    assert cuerpo["campos_extraidos"]["paciente"] == "Juan Pérez"
    assert cuerpo["campos_extraidos"]["edad"] == 30
    assert cuerpo["modelo_usado"] == ia.MODELOS_GEMINI_PREFERIDOS[0]
    assert cuerpo["desde_cache"] is False


def test_analizar_usa_heuristica_si_gemini_falla(client, token, gemini):
    gemini["salida"] = RuntimeError("cuota agotada")
    cuerpo = datos(analizar(client, token, usar_cache=False))
    assert cuerpo["modelo_usado"] == "heuristico"
    assert cuerpo["campos_extraidos"]["edad"] == 30


def test_analizar_ignora_salida_que_no_es_json(client, token, gemini):
    gemini["salida"] = "No puedo ayudar con eso"
    cuerpo = datos(analizar(client, token, usar_cache=False))
    assert cuerpo["modelo_usado"] == "heuristico"


def test_analizar_usa_cache(client, token, gemini, logs):
    primero = datos(analizar(client, token))
    llamadas = gemini["llamadas"]
    segundo = datos(analizar(client, token))
    assert primero["desde_cache"] is False
    assert segundo["desde_cache"] is True
    assert gemini["llamadas"] == llamadas
    assert len(logs.docs) == 2


def test_cache_de_analizar_y_extraer_no_se_mezclan(client, token, gemini):
    gemini["salida"] = json.dumps({"campos": {"nombre": "Ana Gómez", "telefono": "3001234567"}})
    texto = "nombre Ana Gomez telefono 3001234567"
    r = client.post("/api/v1/ia/extraer", headers=cabeceras(token), json={"texto": texto, "tipo": "acompanante"})
    assert r.status_code == 200

    gemini["salida"] = json.dumps(RESPUESTA_ANALISIS)
    r = analizar(client, token, texto=f"acompanante:{texto}")
    assert r.status_code == 200
    assert datos(r)["desde_cache"] is False


def test_analizar_rechaza_texto_enorme(client, token):
    r = analizar(client, token, texto="a" * (ia.MAX_CARACTERES_TEXTO + 1))
    assert r.status_code == 422


def test_extraer_tipo_no_soportado(client, token):
    r = client.post("/api/v1/ia/extraer", headers=cabeceras(token), json={"texto": "nombre Ana", "tipo": "otro"})
    assert r.status_code == 400


def test_extraer_normaliza_campos(client, token, gemini):
    gemini["salida"] = json.dumps({"campos": {
        "nombre": "el nombre es José Muñoz",
        "tipo_documento": "cédula de ciudadanía",
        "numero_documento": "1.007.845.123",
        "telefono": "",
    }})
    r = client.post(
        "/api/v1/ia/extraer",
        headers=cabeceras(token),
        json={"texto": "el nombre es José Muñoz cédula 1007845123", "tipo": "representante", "usar_cache": False},
    )
    campos = datos(r)["campos"]
    assert campos["nombre"] == "José Muñoz"
    assert campos["tipo_documento"] == "CC"
    assert campos["numero_documento"] == "1007845123"
    assert campos["telefono"] == "No especificado"


def test_estadisticas(client, token):
    analizar(client, token)
    analizar(client, token)
    cuerpo = datos(client.get("/api/v1/ia/estadisticas", headers=cabeceras(token)))
    assert cuerpo["total_analisis"] == 2
    assert cuerpo["desde_cache"] == 1
    assert cuerpo["porcentaje_cache"] == 50.0

    otro = datos(client.get("/api/v1/ia/estadisticas", headers=cabeceras(crear_token(sub="8"))))
    assert otro["total_analisis"] == 0


def test_limpiar_cache_solo_borra_lo_viejo(client, token, cache):
    ahora = datetime.now(timezone.utc)
    cache.docs = [
        {"hash": "viejo", "resultado": {}, "fecha_creacion": ahora - timedelta(days=8)},
        {"hash": "nuevo", "resultado": {}, "fecha_creacion": ahora},
    ]
    r = client.delete("/api/v1/ia/cache/limpiar", headers=cabeceras(token))
    assert r.status_code == 200
    assert r.json()["documentos_eliminados"] == 1
    assert [d["hash"] for d in cache.docs] == ["nuevo"]


@pytest.mark.parametrize("texto,esperado", [
    ("CC", "CC"),
    ("C.C.", "CC"),
    ("cédula de ciudadanía", "CC"),
    ("cedula de extranjeria", "CE"),
    ("tarjeta de identidad", "TI"),
    ("registro civil", "RC"),
    ("tipo de documento registro civil", "RC"),
    ("acceso", ""),
    ("", ""),
])
def test_normalizar_tipo_documento(texto, esperado):
    assert ia._normalizar_tipo_doc(texto) == esperado


def test_solo_letras_conserva_tildes():
    assert ia._solo_letras("José Muñoz 123 Ángela") == "José Muñoz Ángela"


def test_heuristica_extrae_edad_con_unidad():
    campos = ia._heuristica_extraccion("nombre Juan Pérez edad 25 años documento 1007845123", "personales")["campos"]
    assert campos["edad"] == "25 años"
    assert campos["numero_documento"] == "1007845123"
    assert campos["nombre"].startswith("Juan Pérez")


def test_email_hablado():
    assert ia._normalizar_email_hablado("juan punto perez arroba gmail punto com") == "juan.perez@gmail.com"


def test_analisis_heuristico():
    resultado = ia.analisis_heuristico("Paciente con caída de su propia altura, tratamiento inmovilización")
    assert resultado["modelo_usado"] == "heuristico"
    assert resultado["tratamiento"] == "inmovilización"
