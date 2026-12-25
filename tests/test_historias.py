"""
Pruebas del servicio de historias clínicas: CRUD, propiedad de las historias, validaciones y estadísticas.
Usa SQLite en un archivo temporal.
"""
import tempfile
import time
import uuid
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from conftest import SECRETO_PRUEBAS, cabeceras, cargar_servicio, crear_token, datos  # noqa: E402

_BD = Path(tempfile.mkdtemp()) / "historias.db"
historias = cargar_servicio("historias", {"URL_BASE_DATOS": f"sqlite:///{_BD}", "SECRETO_JWT": SECRETO_PRUEBAS})


@pytest.fixture
def client():
    with TestClient(historias.app) as c:
        yield c


@pytest.fixture
def usuario():
    # Cada prueba usa su propio id de usuario para no depender de las demás
    return str(uuid.uuid4().int % 10**8)


@pytest.fixture
def token(usuario):
    return crear_token(sub=usuario)


def historia_valida(**cambios):
    base = {
        "paciente": "Paciente Prueba",
        "edad": 35,
        "motivo": "Dolor abdominal de 2 horas de evolución",
        "diagnostico": "Abdomen agudo en estudio",
        "tratamiento": "Sueroterapia",
    }
    base.update(cambios)
    return base


def crear(client, token, **cambios):
    r = client.post("/api/v1/historias", headers=cabeceras(token), json=historia_valida(**cambios))
    assert r.status_code == 201, r.text
    return datos(r)


def test_salud(client):
    assert client.get("/salud").status_code == 200


def test_sin_token(client):
    assert client.get("/api/v1/historias").status_code == 401


def test_rechaza_token_de_refresco(client, usuario):
    token = crear_token(sub=usuario, tipo="refresco")
    assert client.get("/api/v1/historias", headers=cabeceras(token)).status_code == 401


def test_rechaza_token_expirado(client, usuario):
    token = crear_token(sub=usuario, exp=int(time.time()) - 10)
    r = client.get("/api/v1/historias", headers=cabeceras(token))
    assert r.status_code == 401


def test_crear_historia(client, token):
    historia = crear(client, token)
    assert historia["paciente"] == "Paciente Prueba"
    assert historia["estado"] == "incompleta"
    assert historia["consecutivo"].startswith("HC-")
    assert not historia["consecutivo"].startswith("HC-TMP")


def test_consecutivo_no_se_repite_tras_eliminar(client, token):
    primera = crear(client, token)
    segunda = crear(client, token)
    r = client.delete(f"/api/v1/historias/{primera['consecutivo']}", headers=cabeceras(token))
    assert r.status_code == 200

    # Con count()+1 esta creación chocaba con el consecutivo de "segunda"
    tercera = crear(client, token)
    assert tercera["consecutivo"] not in {primera["consecutivo"], segunda["consecutivo"]}


def test_listar_solo_trae_las_propias(client, token):
    crear(client, token, paciente="Paciente Propio")
    otro = crear_token(sub="999999999")
    crear(client, otro, paciente="Paciente Ajeno")

    lista = datos(client.get("/api/v1/historias", headers=cabeceras(token)))
    nombres = {h["paciente"] for h in lista["historias"]}
    assert "Paciente Propio" in nombres
    assert "Paciente Ajeno" not in nombres


@pytest.mark.parametrize("metodo,sufijo,cuerpo", [
    ("get", "", None),
    ("put", "", {"diagnostico": "cambiado por otro usuario"}),
    ("put", "/estado", {"estado": "completa"}),
    ("delete", "", None),
])
def test_otro_usuario_no_accede_a_la_historia(client, token, metodo, sufijo, cuerpo):
    historia = crear(client, token)
    intruso = crear_token(sub="123456789")
    url = f"/api/v1/historias/{historia['consecutivo']}{sufijo}"
    kwargs = {"headers": cabeceras(intruso)}
    if cuerpo is not None:
        kwargs["json"] = cuerpo
    r = getattr(client, metodo)(url, **kwargs)
    assert r.status_code == 404

    intacta = datos(client.get(f"/api/v1/historias/{historia['consecutivo']}", headers=cabeceras(token)))
    assert intacta["diagnostico"] == "Abdomen agudo en estudio"
    assert intacta["estado"] == "incompleta"


def test_actualizar_historia(client, token):
    historia = crear(client, token)
    r = client.put(
        f"/api/v1/historias/{historia['consecutivo']}",
        headers=cabeceras(token),
        json={"diagnostico": "Apendicitis"},
    )
    assert r.status_code == 200
    assert datos(r)["diagnostico"] == "Apendicitis"
    assert datos(r)["paciente"] == "Paciente Prueba"


@pytest.mark.parametrize("cambio", [{"paciente": None}, {"motivo": None}, {"edad": None}, {"paciente": "x" * 201}, {"motivo": "corto"}])
def test_actualizar_rechaza_valores_invalidos(client, token, cambio):
    historia = crear(client, token)
    r = client.put(f"/api/v1/historias/{historia['consecutivo']}", headers=cabeceras(token), json=cambio)
    assert r.status_code == 422


@pytest.mark.parametrize("cambio", [{"paciente": "x" * 201}, {"ubicacion": "x" * 201}, {"id_audio": "x" * 101}, {"edad": 200}])
def test_crear_rechaza_campos_fuera_de_rango(client, token, cambio):
    r = client.post("/api/v1/historias", headers=cabeceras(token), json=historia_valida(**cambio))
    assert r.status_code == 422


def test_completar_guarda_fecha(client, token):
    historia = crear(client, token)
    r = client.put(
        f"/api/v1/historias/{historia['consecutivo']}/estado",
        headers=cabeceras(token),
        json={"estado": "completa"},
    )
    assert r.status_code == 200
    assert datos(r)["estado"] == "completa"
    assert datos(r)["fecha_completado"] is not None


def test_estado_invalido(client, token):
    historia = crear(client, token)
    r = client.put(
        f"/api/v1/historias/{historia['consecutivo']}/estado",
        headers=cabeceras(token),
        json={"estado": "borrada"},
    )
    assert r.status_code == 422


def test_busqueda_por_paciente_escapa_comodines(client, token):
    crear(client, token, paciente="Ana Torres")
    crear(client, token, paciente="100% Real")

    todos = datos(client.get("/api/v1/historias", params={"paciente": "%"}, headers=cabeceras(token)))
    assert [h["paciente"] for h in todos["historias"]] == ["100% Real"]

    ana = datos(client.get("/api/v1/historias", params={"paciente": "ana"}, headers=cabeceras(token)))
    assert [h["paciente"] for h in ana["historias"]] == ["Ana Torres"]


def test_paginacion(client, token):
    for i in range(3):
        crear(client, token, paciente=f"Paciente {i}")
    pagina = datos(client.get("/api/v1/historias", params={"pagina": 2, "por_pagina": 2}, headers=cabeceras(token)))
    assert pagina["total"] == 3
    assert len(pagina["historias"]) == 1
    assert client.get("/api/v1/historias", params={"por_pagina": 500}, headers=cabeceras(token)).status_code == 422


def test_estadisticas(client, token):
    vacio = datos(client.get("/api/v1/historias/estadisticas/resumen", headers=cabeceras(token)))
    assert vacio == {"total_historias": 0, "incompletas": 0, "completas": 0, "ultima_historia": None}

    historia = crear(client, token)
    crear(client, token)
    client.put(f"/api/v1/historias/{historia['consecutivo']}/estado", headers=cabeceras(token), json={"estado": "completa"})

    resumen = datos(client.get("/api/v1/historias/estadisticas/resumen", headers=cabeceras(token)))
    assert resumen["total_historias"] == 2
    assert resumen["completas"] == 1
    assert resumen["incompletas"] == 1


def test_escapar_like():
    assert historias.escapar_like("50%_a\\b") == "50\\%\\_a\\\\b"
