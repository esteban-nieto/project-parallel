"""
Pruebas del servicio de autenticación: registro, login, refresco, cierre de sesión y cambio de contraseña.
Usa SQLite en un archivo temporal y un Redis en memoria.
"""
import tempfile
import uuid
from pathlib import Path

import jwt
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")
pytest.importorskip("bcrypt")
pytest.importorskip("redis")
pytest.importorskip("email_validator")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from conftest import SECRETO_PRUEBAS, RedisFalso, cabeceras, cargar_servicio, datos  # noqa: E402

_BD = Path(tempfile.mkdtemp()) / "auth.db"
auth = cargar_servicio(
    "autenticacion",
    {"URL_BASE_DATOS": f"sqlite:///{_BD}", "SECRETO_JWT": SECRETO_PRUEBAS, "URL_REDIS": "redis://localhost:6379/0"},
)


@pytest.fixture
def redis_falso(monkeypatch):
    falso = RedisFalso()
    monkeypatch.setattr(auth, "cliente_redis", falso)
    return falso


@pytest.fixture
def client(redis_falso):
    with TestClient(auth.app) as c:
        yield c


def nombre_unico():
    return f"user{uuid.uuid4().hex[:10]}"


def registrar_y_entrar(client, usuario=None, contrasena="clave-segura-1"):
    usuario = usuario or nombre_unico()
    r = client.post("/api/v1/auth/registro", json={"usuario": usuario, "contrasena": contrasena})
    assert r.status_code == 201, r.text
    r = client.post("/api/v1/auth/login", json={"usuario": usuario, "contrasena": contrasena})
    assert r.status_code == 200, r.text
    return usuario, datos(r)


def test_salud(client):
    r = client.get("/salud")
    assert r.status_code == 200
    assert datos(r)["estado"] == "saludable"


def test_raiz_exige_token(client):
    assert client.get("/").status_code in (401, 403)


def test_registro_devuelve_respuesta_envuelta(client):
    usuario = nombre_unico()
    r = client.post(
        "/api/v1/auth/registro",
        json={"usuario": usuario.upper(), "contrasena": "password123", "email": "Ana@Correo.com", "rol": "admin"},
    )
    assert r.status_code == 201
    cuerpo = datos(r)
    assert cuerpo["usuario"] == usuario
    assert cuerpo["email"] == "ana@correo.com"
    # El rol nunca lo decide el cliente
    assert cuerpo["rol"] == "paramedico"
    assert "contrasena_hash" not in cuerpo


def test_registro_duplicado(client):
    usuario = nombre_unico()
    client.post("/api/v1/auth/registro", json={"usuario": usuario, "contrasena": "pass123"})
    r = client.post("/api/v1/auth/registro", json={"usuario": usuario, "contrasena": "otra123"})
    assert r.status_code == 400


def test_registro_rechaza_contrasena_de_mas_de_72_bytes(client):
    r = client.post("/api/v1/auth/registro", json={"usuario": nombre_unico(), "contrasena": "ñ" * 40})
    assert r.status_code == 422


def test_login_entrega_tokens_con_sesion(client):
    _, tokens = registrar_y_entrar(client)
    assert tokens["tipo_token"] == "bearer"
    acceso = jwt.decode(tokens["token_acceso"], SECRETO_PRUEBAS, algorithms=["HS256"])
    refresco = jwt.decode(tokens["token_refresco"], SECRETO_PRUEBAS, algorithms=["HS256"])
    assert acceso["sid"] == refresco["sid"]
    assert "iat" in acceso
    assert refresco["tipo"] == "refresco"


@pytest.mark.parametrize("usuario,contrasena", [("noexiste", "loquesea1"), (None, "incorrecta")])
def test_login_invalido(client, usuario, contrasena):
    existente, _ = registrar_y_entrar(client)
    r = client.post("/api/v1/auth/login", json={"usuario": usuario or existente, "contrasena": contrasena})
    assert r.status_code == 401
    assert r.json()["detail"] == "Usuario o contraseña incorrectos"


def test_yo_con_token(client):
    usuario, tokens = registrar_y_entrar(client)
    r = client.get("/api/v1/auth/yo", headers=cabeceras(tokens["token_acceso"]))
    assert r.status_code == 200
    assert datos(r)["usuario"] == usuario


def test_yo_rechaza_token_de_refresco(client):
    _, tokens = registrar_y_entrar(client)
    r = client.get("/api/v1/auth/yo", headers=cabeceras(tokens["token_refresco"]))
    assert r.status_code == 401


def test_yo_rechaza_token_firmado_con_otro_secreto(client):
    token = jwt.encode({"sub": "1", "exp": 9999999999}, "otro-secreto-cualquiera-de-32-bytes!!", algorithm="HS256")
    r = client.get("/api/v1/auth/yo", headers=cabeceras(token))
    assert r.status_code == 401


def test_yo_rechaza_token_sin_firma(client):
    token = jwt.encode({"sub": "1", "exp": 9999999999}, None, algorithm="none")
    r = client.get("/api/v1/auth/yo", headers=cabeceras(token))
    assert r.status_code == 401


def test_refrescar(client):
    _, tokens = registrar_y_entrar(client)
    r = client.post("/api/v1/auth/refrescar", headers=cabeceras(tokens["token_refresco"]))
    assert r.status_code == 200
    nuevo = datos(r)["token_acceso"]
    assert client.get("/api/v1/auth/yo", headers=cabeceras(nuevo)).status_code == 200


def test_refrescar_rechaza_token_de_acceso(client):
    _, tokens = registrar_y_entrar(client)
    r = client.post("/api/v1/auth/refrescar", headers=cabeceras(tokens["token_acceso"]))
    assert r.status_code == 401


def test_cerrar_sesion_invalida_acceso_y_refresco(client):
    _, tokens = registrar_y_entrar(client)
    r = client.post("/api/v1/auth/cerrar-sesion", headers=cabeceras(tokens["token_acceso"]))
    assert r.status_code == 200

    assert client.get("/api/v1/auth/yo", headers=cabeceras(tokens["token_acceso"])).status_code == 401
    r = client.post("/api/v1/auth/refrescar", headers=cabeceras(tokens["token_refresco"]))
    assert r.status_code == 401


def test_cerrar_sesion_no_afecta_otras_sesiones(client):
    usuario, tokens = registrar_y_entrar(client)
    otra = datos(client.post("/api/v1/auth/login", json={"usuario": usuario, "contrasena": "clave-segura-1"}))
    client.post("/api/v1/auth/cerrar-sesion", headers=cabeceras(tokens["token_acceso"]))
    assert client.get("/api/v1/auth/yo", headers=cabeceras(otra["token_acceso"])).status_code == 200


def test_cambiar_contrasena_revoca_tokens_anteriores(client, redis_falso):
    usuario, tokens = registrar_y_entrar(client)
    r = client.put(
        "/api/v1/auth/cambiar-contrasena",
        headers=cabeceras(tokens["token_acceso"]),
        json={"contrasena_actual": "clave-segura-1", "contrasena_nueva": "clave-nueva-2"},
    )
    assert r.status_code == 200

    # Se fuerza que la revocación sea posterior a la emisión aunque todo ocurra en el mismo segundo
    clave = next(k for k in redis_falso.valores if k.startswith("revocado_desde:"))
    redis_falso.valores[clave] = str(int(redis_falso.valores[clave]) + 1)

    assert client.get("/api/v1/auth/yo", headers=cabeceras(tokens["token_acceso"])).status_code == 401
    assert client.post("/api/v1/auth/refrescar", headers=cabeceras(tokens["token_refresco"])).status_code == 401

    viejo = client.post("/api/v1/auth/login", json={"usuario": usuario, "contrasena": "clave-segura-1"})
    assert viejo.status_code == 401


def test_cambiar_contrasena_con_actual_incorrecta(client):
    _, tokens = registrar_y_entrar(client)
    r = client.put(
        "/api/v1/auth/cambiar-contrasena",
        headers=cabeceras(tokens["token_acceso"]),
        json={"contrasena_actual": "no-es-esta", "contrasena_nueva": "clave-nueva-2"},
    )
    assert r.status_code == 400
