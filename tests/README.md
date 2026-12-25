# Tests - Project Parallel

Pruebas con pytest para los 4 microservicios. No necesitan Postgres, Redis, MongoDB, Gemini ni Whisper:

- Autenticación e Historias usan SQLite en un archivo temporal.
- Redis, MongoDB y GridFS se reemplazan por dobles en memoria (`conftest.py`).
- Whisper y `google.generativeai` se sustituyen por módulos falsos antes de importar cada servicio,
  así que no hace falta instalar torch ni openai-whisper para correr las pruebas.

Cada `main.py` se carga con un nombre de módulo propio (`servicio_<nombre>`), por eso se puede
correr toda la carpeta de una vez sin que un servicio tape a otro.

## Instalación

Desde la raíz del proyecto:

```bash
pip install -r tests/requirements.txt
```

## Ejecución

```bash
pytest tests/ -v
```

Para un solo servicio:

```bash
pytest tests/test_autenticacion.py -v
pytest tests/test_historias.py -v
pytest tests/test_audio.py -v
pytest tests/test_ia.py -v
```

Si falta alguna dependencia, el archivo de ese servicio se marca como omitido en lugar de fallar.

## Cobertura

- **Autenticación**: registro (rol forzado, correo en minúsculas, duplicados, contraseñas de más de 72 bytes),
  login correcto e incorrecto, tokens de acceso y refresco, tokens con otra firma o sin firma, refresco,
  cierre de sesión que invalida también el refresco, cambio de contraseña que revoca tokens anteriores.
- **Historias**: CRUD, consecutivo que no se repite tras borrar, aislamiento entre usuarios (404 a historias ajenas),
  validaciones de longitud y nulos, búsqueda con comodines escapados, paginación y estadísticas.
- **Audio**: subida y transcripción en segundo plano, rechazo por tipo, extensión, firma del archivo y tamaño,
  saneo del nombre, limpieza del archivo si falla Mongo, acceso de otro usuario, descarga, borrado y listado.
- **IA**: análisis con Gemini y con la heurística de respaldo, caché y separación de claves entre `/analizar`
  y `/extraer`, límites de texto, normalización de campos, estadísticas y limpieza de caché.
