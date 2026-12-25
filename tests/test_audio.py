"""
Pruebas del servicio de audio: subida con validaciones, transcripción en segundo plano,
propiedad de los audios, descarga, borrado y listado.
Whisper, MongoDB y GridFS se reemplazan por dobles en memoria.
"""
import types
from io import BytesIO
from unittest.mock import AsyncMock

import jwt
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("motor")
pytest.importorskip("httpx")

from bson import ObjectId  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from gridfs.errors import NoFile  # noqa: E402

from conftest import SECRETO_PRUEBAS, ColeccionFalsa, cabeceras, cargar_servicio, crear_token, datos  # noqa: E402


class ModeloWhisperFalso:
    def __init__(self):
        self.texto = "eh pues el paciente refiere dolor torácico ."
        self.error = None

    def transcribe(self, ruta, **kwargs):
        if self.error:
            raise self.error
        return {"text": self.texto}


whisper_falso = types.ModuleType("whisper")
whisper_falso.load_model = lambda nombre: ModeloWhisperFalso()

audio = cargar_servicio(
    "audio",
    {"SECRETO_JWT": SECRETO_PRUEBAS, "URL_MONGODB": "mongodb://localhost:27017"},
    modulos_falsos={"whisper": whisper_falso},
)

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 64


class BucketFalso:
    def __init__(self):
        self.archivos = {}

    async def upload_from_stream(self, nombre, contenido, metadata=None):
        oid = ObjectId()
        self.archivos[oid] = (nombre, contenido, metadata)
        return oid

    async def open_download_stream(self, oid):
        if oid not in self.archivos:
            raise NoFile("no existe")
        contenido = self.archivos[oid][1]
        return types.SimpleNamespace(read=AsyncMock(return_value=contenido))

    async def delete(self, oid):
        if oid not in self.archivos:
            raise NoFile("no existe")
        del self.archivos[oid]


@pytest.fixture
def coleccion(monkeypatch):
    falsa = ColeccionFalsa()
    monkeypatch.setattr(audio, "coleccion_audios", falsa)
    return falsa


@pytest.fixture
def bucket(monkeypatch):
    falso = BucketFalso()
    monkeypatch.setattr(audio, "bucket_archivos", falso)
    return falso


@pytest.fixture
def modelo(monkeypatch):
    falso = ModeloWhisperFalso()
    monkeypatch.setattr(audio, "modelo_whisper", falso)
    return falso


@pytest.fixture
def client(coleccion, bucket, modelo, monkeypatch):
    monkeypatch.setattr(audio, "bd", types.SimpleNamespace(command=AsyncMock(return_value={"ok": 1})))
    with TestClient(audio.app) as c:
        yield c


@pytest.fixture
def token():
    return crear_token(sub="1")


def subir(client, token, nombre="grabacion.wav", contenido=WAV, tipo="audio/wav"):
    return client.post(
        "/api/v1/audio/subir",
        headers=cabeceras(token),
        files={"archivo": (nombre, BytesIO(contenido), tipo)},
    )


def test_salud(client):
    assert client.get("/salud").status_code == 200


def test_sin_token(client):
    assert client.get("/api/v1/audio/usuario/listar").status_code == 401


def test_subir_y_transcribir(client, token, bucket):
    r = subir(client, token)
    assert r.status_code == 200, r.text
    id_audio = r.json()["id_audio"]
    assert len(bucket.archivos) == 1

    # TestClient ejecuta la tarea en segundo plano antes de devolver la respuesta
    estado = datos(client.get(f"/api/v1/audio/{id_audio}/estado", headers=cabeceras(token)))
    assert estado["estado"] == "completado"
    assert estado["transcripcion"] == "El paciente refiere dolor torácico."


def test_transcripcion_fallida_no_expone_el_error(client, token, modelo):
    modelo.error = RuntimeError("ffmpeg: /tmp/tmpabc.wav: Invalid data")
    id_audio = subir(client, token).json()["id_audio"]
    estado = datos(client.get(f"/api/v1/audio/{id_audio}/estado", headers=cabeceras(token)))
    assert estado["estado"] == "fallido"
    assert "/tmp" not in estado["error"]


def test_acepta_content_type_con_parametros(client, token):
    ogg = b"OggS" + b"\x00" * 60
    r = subir(client, token, nombre="grabacion.ogg", contenido=ogg, tipo="audio/ogg;codecs=opus")
    assert r.status_code == 200


@pytest.mark.parametrize("nombre,contenido,tipo,codigo", [
    ("nota.txt", b"hola", "text/plain", 400),
    ("virus.exe", WAV, "audio/wav", 400),
    ("pagina.wav", b"<html><script>alert(1)</script></html>", "audio/wav", 400),
    ("vacio.wav", b"", "audio/wav", 400),
])
def test_rechaza_archivos_que_no_son_audio(client, token, coleccion, bucket, nombre, contenido, tipo, codigo):
    r = subir(client, token, nombre=nombre, contenido=contenido, tipo=tipo)
    assert r.status_code == codigo
    assert coleccion.docs == []
    assert bucket.archivos == {}


def test_rechaza_audio_demasiado_grande(client, token, monkeypatch, bucket):
    monkeypatch.setattr(audio, "MAX_BYTES_AUDIO", 1024)
    r = subir(client, token, contenido=WAV + b"\x00" * 4096)
    assert r.status_code == 413
    assert bucket.archivos == {}


def test_nombre_de_archivo_se_sanea(client, token, coleccion):
    r = subir(client, token, nombre="../../<img src=x onerror=alert(1)>.wav")
    assert r.status_code == 200
    guardado = coleccion.docs[0]["nombre_archivo_original"]
    assert "/" not in guardado and "<" not in guardado and ".." not in guardado
    assert guardado.endswith(".wav")


def test_si_falla_mongo_se_borra_el_archivo(client, token, coleccion, bucket, monkeypatch):
    async def falla(doc):
        raise RuntimeError("mongo caído")

    monkeypatch.setattr(coleccion, "insert_one", falla)
    with pytest.raises(RuntimeError):
        subir(client, token)
    assert bucket.archivos == {}


@pytest.mark.parametrize("metodo,ruta", [
    ("get", "/estado"),
    ("get", "/descargar"),
    ("delete", ""),
])
def test_otro_usuario_no_accede_al_audio(client, token, metodo, ruta, bucket):
    id_audio = subir(client, token).json()["id_audio"]
    intruso = crear_token(sub="2")
    r = getattr(client, metodo)(f"/api/v1/audio/{id_audio}{ruta}", headers=cabeceras(intruso))
    assert r.status_code == 403
    assert len(bucket.archivos) == 1


def test_id_con_operadores_de_mongo_no_encuentra_nada(client, token):
    subir(client, token)
    r = client.get('/api/v1/audio/{"$ne": null}/estado', headers=cabeceras(token))
    assert r.status_code == 404


def test_descargar(client, token):
    id_audio = subir(client, token, nombre="mi audio ñ.wav").json()["id_audio"]
    r = client.get(f"/api/v1/audio/{id_audio}/descargar", headers=cabeceras(token))
    assert r.status_code == 200
    assert r.content == WAV
    assert r.headers["x-content-type-options"] == "nosniff"
    disposicion = r.headers["content-disposition"]
    assert disposicion.isascii()
    assert "/" not in disposicion.split("filename=")[1]


def test_eliminar(client, token, bucket, coleccion):
    id_audio = subir(client, token).json()["id_audio"]
    r = client.delete(f"/api/v1/audio/{id_audio}", headers=cabeceras(token))
    assert r.status_code == 200
    assert bucket.archivos == {}
    assert coleccion.docs == []
    assert client.get(f"/api/v1/audio/{id_audio}/estado", headers=cabeceras(token)).status_code == 404


def test_listar_solo_los_propios(client, token):
    subir(client, token)
    subir(client, crear_token(sub="2"))
    lista = datos(client.get("/api/v1/audio/usuario/listar", headers=cabeceras(token)))
    assert lista["total"] == 1


@pytest.mark.parametrize("limite", [0, -1, 1000])
def test_listar_limite_acotado(client, token, limite):
    r = client.get("/api/v1/audio/usuario/listar", params={"limite": limite}, headers=cabeceras(token))
    assert r.status_code == 422


def test_token_sin_sub(client, token):
    sin_sub = jwt.encode({"usuario": "x", "exp": 9999999999}, SECRETO_PRUEBAS, algorithm="HS256")
    assert client.get("/api/v1/audio/usuario/listar", headers=cabeceras(sin_sub)).status_code == 401
    assert client.get("/api/v1/audio/usuario/listar", headers=cabeceras(token)).status_code == 200


@pytest.mark.parametrize("cabecera,esperado", [
    (b"RIFF\x00\x00\x00\x00WAVE", True),
    (b"OggS\x00\x02", True),
    (b"\x1aE\xdf\xa3\x01\x00", True),
    (b"ID3\x04\x00", True),
    (b"\x00\x00\x00\x20ftypM4A ", True),
    (b"fLaC\x00", True),
    (b"\xff\xfb\x90\x00", True),
    (b"<html>", False),
    (b"MZ\x90\x00", False),
    (b"", False),
])
def test_parece_audio(cabecera, esperado):
    assert audio.parece_audio(cabecera) is esperado


def test_limpiar_transcripcion():
    assert audio.limpiar_transcripcion("eh pues   la paciente , o sea , refiere mmm dolor .") == "La paciente, refiere dolor."
    assert audio.limpiar_transcripcion("presión 120/80, pulso 90.") == "Presión 120/80, pulso 90."
    assert audio.limpiar_transcripcion(None) == ""
