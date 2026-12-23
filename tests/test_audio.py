"""
Tests del microservicio de Audio: subida, estado, listado.
Mocks: GridFS, Whisper, MongoDB.
"""
import os
import sys
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "servicios", "audio"))

# Mock Whisper load_model antes de import (se ejecuta a nivel de módulo)
with patch("whisper.load_model") as _:
    _.return_value = MagicMock(transcribe=MagicMock(return_value={"text": "Transcripción de prueba."}))
    import main as audio_main  # noqa: E402


@pytest.fixture
def mock_mongo():
    inserted = {}

    async def insert_one(doc):
        inserted["doc"] = doc
        return MagicMock(inserted_id=doc.get("_id", "id"))

    async def find_one(query):
        if inserted.get("doc"):
            d = inserted["doc"].copy()
            d["id_archivo"] = "65a1b2c3d4e5f60718293a4b"
            d["nombre_archivo_original"] = "test.wav"
            return d
        return None

    async def update_one(*args, **kwargs):
        return None

    async def delete_one(*args, **kwargs):
        return None

    col = MagicMock()
    col.insert_one = insert_one
    col.find_one = find_one
    col.update_one = update_one
    col.delete_one = delete_one
    with patch.object(audio_main, "coleccion_audios", col):
        yield col


@pytest.fixture
def mock_gridfs():
    flujo = MagicMock(read=AsyncMock(return_value=b"fake"))
    bucket = MagicMock(
        upload_from_stream=AsyncMock(return_value="65a1b2c3d4e5f60718293a4b"),
        open_download_stream=AsyncMock(return_value=flujo),
        delete=AsyncMock(return_value=None),
    )
    with patch.object(audio_main, "bucket_archivos", bucket):
        yield bucket


@pytest.fixture
def client(mock_mongo, mock_gridfs):
    with TestClient(audio_main.app) as c:
        yield c


@pytest.fixture
def token():
    import jwt
    return jwt.encode(
        {"sub": "1", "usuario": "test"},
        os.getenv("SECRETO_JWT", "test-secret"),
        algorithm="HS256",
    )


def test_raiz(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Audio" in r.json().get("servicio", "")


def test_salud(client):
    r = client.get("/salud")
    assert r.status_code == 200


def test_subir_audio(client, token):
    # BackgroundTasks: TestClient ejecuta tareas en background después del request
    data = (b"x" * 1000, "test.wav")
    r = client.post(
        "/api/v1/audio/subir",
        headers={"Authorization": f"Bearer {token}"},
        files={"archivo": ("grabacion.wav", BytesIO(b"fake audio content"), "audio/wav")},
    )
    assert r.status_code == 200
    body = r.json()
    assert "id_audio" in body
    assert body.get("estado") == "pendiente"


def test_listar_sin_token(client):
    r = client.get("/api/v1/audio/usuario/listar")
    assert r.status_code == 403


def test_descargar_y_eliminar_usan_gridfs(client, token, mock_gridfs):
    cabeceras = {"Authorization": f"Bearer {token}"}
    subida = client.post(
        "/api/v1/audio/subir",
        headers=cabeceras,
        files={"archivo": ("../grabacion.wav", BytesIO(b"audio"), "audio/wav")},
    )
    id_audio = subida.json()["id_audio"]
    mock_gridfs.upload_from_stream.assert_awaited()

    descarga = client.get(f"/api/v1/audio/{id_audio}/descargar", headers=cabeceras)
    assert descarga.status_code == 200
    assert descarga.content == b"fake"
    assert "/" not in descarga.headers["content-disposition"].split("filename=")[1]

    borrado = client.delete(f"/api/v1/audio/{id_audio}", headers=cabeceras)
    assert borrado.status_code == 200
    mock_gridfs.delete.assert_awaited()
