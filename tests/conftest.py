"""
Utilidades compartidas por las pruebas de los cuatro microservicios.

Cada servicio tiene su propio main.py; se cargan con nombres de módulo distintos
para que no se pisen entre sí cuando pytest corre toda la carpeta.
"""
import importlib.util
import os
import sys
import time
import types
from pathlib import Path

import jwt

RAIZ = Path(__file__).resolve().parents[1]
SECRETO_PRUEBAS = "secreto-de-pruebas-con-longitud-suficiente-para-hs256"


def cargar_servicio(nombre: str, entorno: dict, modulos_falsos: dict | None = None):
    """Importa servicios/<nombre>/main.py como un módulo independiente."""
    clave = f"servicio_{nombre}"
    if clave in sys.modules:
        return sys.modules[clave]
    os.environ.update(entorno)
    for nombre_modulo, modulo in (modulos_falsos or {}).items():
        sys.modules.setdefault(nombre_modulo, modulo)
    ruta = RAIZ / "servicios" / nombre / "main.py"
    spec = importlib.util.spec_from_file_location(clave, ruta)
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[clave] = modulo
    spec.loader.exec_module(modulo)
    return modulo


def crear_token(sub="1", usuario="paramedico1", secreto=SECRETO_PRUEBAS, **extra):
    carga = {"sub": str(sub), "usuario": usuario, "rol": "paramedico", "exp": int(time.time()) + 600}
    carga.update(extra)
    return jwt.encode(carga, secreto, algorithm="HS256")


def cabeceras(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def datos(respuesta) -> dict:
    """Contenido de la respuesta envuelta {estado, datos, mensaje}."""
    cuerpo = respuesta.json()
    assert cuerpo.get("estado") == "ok", cuerpo
    return cuerpo["datos"]


class RedisFalso:
    """Lo mínimo de redis-py que usa el servicio de autenticación."""

    def __init__(self):
        self.valores = {}

    def setex(self, clave, ttl, valor):
        self.valores[clave] = str(valor)

    def exists(self, clave):
        return 1 if clave in self.valores else 0

    def get(self, clave):
        return self.valores.get(clave)

    def ping(self):
        return True


def _coincide(doc: dict, filtro: dict) -> bool:
    return all(doc.get(k) == v for k, v in filtro.items())


class CursorFalso:
    def __init__(self, docs):
        self.docs = list(docs)

    def sort(self, campo, direccion):
        self.docs.sort(key=lambda d: d.get(campo), reverse=direccion < 0)
        return self

    def limit(self, n):
        self.docs = self.docs[:n]
        return self

    async def to_list(self, length=None):
        return self.docs if length is None else self.docs[:length]


class ColeccionFalsa:
    """Colección de Motor en memoria. Filtra solo por igualdad, como hacen los servicios."""

    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        self.docs.append(dict(doc))
        return types.SimpleNamespace(inserted_id=doc.get("_id"))

    async def find_one(self, filtro):
        for doc in self.docs:
            if _coincide(doc, filtro):
                return dict(doc)
        return None

    async def update_one(self, filtro, cambios, upsert=False):
        for doc in self.docs:
            if _coincide(doc, filtro):
                doc.update(cambios.get("$set", {}))
                return types.SimpleNamespace(matched_count=1)
        if upsert:
            nuevo = dict(filtro)
            nuevo.update(cambios.get("$set", {}))
            self.docs.append(nuevo)
        return types.SimpleNamespace(matched_count=0)

    async def delete_one(self, filtro):
        antes = len(self.docs)
        self.docs = [d for d in self.docs if not _coincide(d, filtro)]
        return types.SimpleNamespace(deleted_count=antes - len(self.docs))

    async def delete_many(self, filtro):
        limite = filtro.get("fecha_creacion", {}).get("$lt")
        antes = len(self.docs)
        if limite is not None:
            self.docs = [d for d in self.docs if d.get("fecha_creacion") and d["fecha_creacion"] >= limite]
        return types.SimpleNamespace(deleted_count=antes - len(self.docs))

    async def count_documents(self, filtro):
        return sum(1 for d in self.docs if _coincide(d, filtro))

    def find(self, filtro):
        return CursorFalso(d for d in self.docs if _coincide(d, filtro))

    def aggregate(self, pipeline):
        filtro = pipeline[0].get("$match", {})
        tiempos = [d["tiempo_ms"] for d in self.docs if _coincide(d, filtro)]
        if not tiempos:
            return CursorFalso([])
        return CursorFalso([{"_id": None, "tiempo_promedio": sum(tiempos) / len(tiempos)}])
