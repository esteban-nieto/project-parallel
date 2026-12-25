# servicios/audio/main.py
"""
Microservicio de Procesamiento de Audio - Project Parallel
Maneja grabación, almacenamiento y transcripción de audio con Whisper
"""

from fastapi import FastAPI, File, UploadFile, HTTPException, BackgroundTasks, Depends, Header, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Optional, List
import os
import uuid
from datetime import datetime, timezone
import asyncio
from bson import ObjectId
from bson.errors import InvalidId
from gridfs.errors import NoFile
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorGridFSBucket
import whisper
import tempfile
import io
import re
import jwt
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(dotenv_path=Path(__file__).resolve().parents[2] / ".env")

# ==================== CONFIGURACIÓN ====================
URL_MONGODB = os.getenv("URL_MONGODB", os.getenv("MONGODB_URL", "mongodb://localhost:27017"))
SECRETO_JWT = os.getenv("SECRETO_JWT", os.getenv("JWT_SECRET", ""))
WHISPER_MODELO = os.getenv("WHISPER_MODELO", "tiny")
WHISPER_IDIOMA = os.getenv("WHISPER_IDIOMA", "es")
WHISPER_BEAM_SIZE = int(os.getenv("WHISPER_BEAM_SIZE", "3"))
WHISPER_BEST_OF = int(os.getenv("WHISPER_BEST_OF", "3"))
WHISPER_TEMPERATURA = float(os.getenv("WHISPER_TEMPERATURA", "0"))
WHISPER_CONDITION_PREV = os.getenv("WHISPER_CONDITION_PREV", "false").lower() == "true"
MAX_BYTES_AUDIO = int(os.getenv("AUDIO_MAX_MB", "25")) * 1024 * 1024
EXTENSIONES_AUDIO = {".wav", ".webm", ".ogg", ".oga", ".opus", ".mp3", ".m4a", ".mp4", ".aac", ".flac"}

if not SECRETO_JWT:
    raise RuntimeError("SECRETO_JWT/JWT_SECRET es obligatorio")

# ==================== CLIENTES ====================
app = FastAPI(
    title="Project Parallel - Servicio de Audio",
    version="1.0.0",
    description="Microservicio de procesamiento de audio con transcripción automática"
)

# CORS
_origenes = {o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()}
_origenes.add("http://localhost:5173")
_origenes.add("http://localhost:5174")
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(_origenes),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Cliente MongoDB
cliente_mongo = AsyncIOMotorClient(URL_MONGODB)
bd = cliente_mongo.project_parallel
coleccion_audios = bd.audios

# Los archivos de audio se guardan en MongoDB con GridFS
bucket_archivos = AsyncIOMotorGridFSBucket(bd, bucket_name="archivos_audio")

# Modelo Whisper (se carga una vez al inicio)
print("🔄 Cargando modelo Whisper...")
modelo_whisper = whisper.load_model(WHISPER_MODELO)
print(f"✅ Modelo Whisper cargado ({WHISPER_MODELO})")
# Whisper en CPU consume mucha memoria; varias transcripciones a la vez tumban el contenedor
semaforo_whisper = asyncio.Semaphore(max(1, int(os.getenv("WHISPER_CONCURRENCIA", "1"))))

# ==================== ESQUEMAS ====================
class RespuestaSubidaAudio(BaseModel):
    id_audio: str = Field(..., description="ID único del audio")
    estado: str = Field(..., description="Estado del procesamiento")
    mensaje: str = Field(..., description="Mensaje informativo")

class RespuestaEstadoAudio(BaseModel):
    id_audio: str
    estado: str  # pendiente, procesando, completado, fallido
    transcripcion: Optional[str] = None
    duracion_segundos: Optional[float] = None
    fecha_creacion: datetime
    fecha_procesamiento: Optional[datetime] = None
    error: Optional[str] = None
    transcripcion_raw: Optional[str] = None
    tokens_muestra: Optional[List[str]] = None

class SolicitudTranscripcion(BaseModel):
    id_audio: str = Field(..., description="ID del audio a transcribir")

def respuesta_ok(datos, mensaje: str = "Operación exitosa") -> dict:
    return {"estado": "ok", "datos": datos, "mensaje": mensaje
    }

# ==================== FUNCIONES AUXILIARES ====================

def verificar_token(authorization: Optional[str] = Header(None)) -> dict:
    """Verificar token JWT y extraer información del usuario"""
    if not authorization:
        raise HTTPException(status_code=401, detail="Token no proporcionado")
    
    try:
        # Extraer token del header "Bearer {token}"
        esquema, token = authorization.split()
        if esquema.lower() != "bearer":
            raise HTTPException(status_code=401, detail="Esquema de autorización inválido")
        
        # Decodificar token
        payload = jwt.decode(token, SECRETO_JWT, algorithms=["HS256"])
        if payload.get("tipo") == "refresco":
            raise HTTPException(status_code=401, detail="Token inválido")
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expirado")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Token inválido")
    except Exception:
        raise HTTPException(status_code=401, detail="Error de autenticación")

def id_usuario_de(datos_usuario: dict) -> int:
    try:
        return int(datos_usuario.get("sub"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Token inválido")

def nombre_archivo_seguro(nombre: Optional[str]) -> str:
    base = os.path.basename((nombre or "").replace("\\", "/"))
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".")
    raiz, ext = os.path.splitext(base)
    return (raiz[:100] + ext[:10]) or "audio"

def parece_audio(cabecera: bytes) -> bool:
    """Revisa la firma de los formatos que aceptamos; el content-type lo manda el cliente y no basta."""
    if cabecera[:4] == b"RIFF" and cabecera[8:12] == b"WAVE":
        return True
    if cabecera[:4] in (b"OggS", b"fLaC", b"\x1aE\xdf\xa3"):
        return True
    if cabecera[:3] == b"ID3" or cabecera[4:8] == b"ftyp":
        return True
    # Trama MP3/AAC sin etiqueta ID3
    return len(cabecera) >= 2 and cabecera[0] == 0xFF and (cabecera[1] & 0xE0) == 0xE0

async def leer_con_limite(archivo: UploadFile, limite: int) -> bytes:
    partes = []
    total = 0
    while True:
        bloque = await archivo.read(1024 * 1024)
        if not bloque:
            break
        total += len(bloque)
        if total > limite:
            raise HTTPException(
                status_code=413,
                detail=f"El audio supera el máximo de {limite // (1024 * 1024)} MB"
            )
        partes.append(bloque)
    return b"".join(partes)

async def guardar_archivo(
    contenido_archivo: bytes,
    nombre_archivo: str,
    content_type: str = "application/octet-stream",
) -> str:
    """Guardar el audio en GridFS y retornar su id"""
    id_archivo = await bucket_archivos.upload_from_stream(
        nombre_archivo or "audio",
        contenido_archivo,
        metadata={"content_type": content_type or "application/octet-stream"},
    )
    return str(id_archivo)

async def obtener_archivo(id_archivo: str) -> bytes:
    """Leer el audio desde GridFS"""
    try:
        flujo = await bucket_archivos.open_download_stream(ObjectId(id_archivo))
        return await flujo.read()
    except (NoFile, InvalidId):
        raise HTTPException(status_code=404, detail="Audio no encontrado")

async def eliminar_archivo(id_archivo: str) -> None:
    try:
        await bucket_archivos.delete(ObjectId(id_archivo))
    except (NoFile, InvalidId):
        pass

def limpiar_transcripcion(texto: str) -> str:
    """Limpiar transcripción de muletillas y normalizar"""
    if not isinstance(texto, str):
        return ""
    
    # Muletillas a eliminar
    muletillas = [
        r"\beh\b", r"\beste\b", r"\bpues\b", r"\bo sea\b", 
        r"\bmmm\b", r"\bajá\b", r"\bem\b", r"\bah\b", 
        r"\bdigamos\b", r"\bentonces\b"
    ]
    
    for muletilla in muletillas:
        texto = re.sub(muletilla, " ", texto, flags=re.IGNORECASE)
    
    # Normalizar espacios
    texto = re.sub(r"\s+", " ", texto)
    texto = re.sub(r"\s+([.,!?;:])", r"\1", texto)
    # Al quitar una muletilla entre comas quedaba ",,"
    texto = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", texto)
    texto = texto.strip()
    
    # Capitalizar primera letra
    if texto:
        texto = texto[0].upper() + texto[1:]
    
    return texto

async def transcribir_audio(id_audio: str):
    """Tarea en segundo plano para transcribir audio usando Whisper"""
    try:
        # Actualizar estado a procesando
        await coleccion_audios.update_one(
            {"_id": id_audio},
            {
                "$set": {
                    "estado": "procesando",
                    "fecha_inicio_procesamiento": datetime.now(timezone.utc)
                }
            }
        )
        
        # Obtener metadata del audio
        doc_audio = await coleccion_audios.find_one({"_id": id_audio})
        if not doc_audio:
            raise Exception("Documento de audio no encontrado")
        
        bytes_audio = await obtener_archivo(doc_audio["id_archivo"])
        
        # Guardar en archivo temporal para Whisper
        _, ext = os.path.splitext(doc_audio.get("nombre_archivo_original") or "")
        if ext.lower() not in EXTENSIONES_AUDIO:
            ext = ".wav"
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(bytes_audio)
            ruta_tmp = tmp.name
        
        try:
            # Transcribir con Whisper en hilo aparte para no bloquear el event loop
            print(f"🎙️ Transcribiendo audio {id_audio}...")
            transcribe_kwargs = {
                "fp16": False,
                "language": WHISPER_IDIOMA,
                "beam_size": WHISPER_BEAM_SIZE,
                "best_of": WHISPER_BEST_OF,
                "temperature": WHISPER_TEMPERATURA,
                "condition_on_previous_text": WHISPER_CONDITION_PREV,
                "verbose": False,
            }
            inicio = datetime.now(timezone.utc)
            async with semaforo_whisper:
                resultado = await asyncio.to_thread(
                    modelo_whisper.transcribe,
                    ruta_tmp,
                    **transcribe_kwargs,
                )
            duracion_ms = int((datetime.now(timezone.utc) - inicio).total_seconds() * 1000)
            transcripcion_raw = resultado.get("text", "").strip()
            
            # Limpiar transcripción
            transcripcion = limpiar_transcripcion(transcripcion_raw)
            
            print(f"✅ Transcripción de {id_audio} completada en {duracion_ms} ms")
            
            # Actualizar documento con transcripción
            await coleccion_audios.update_one(
                {"_id": id_audio},
                {
                    "$set": {
                        "estado": "completado",
                        "transcripcion": transcripcion,
                        "transcripcion_raw": transcripcion_raw,
                        "fecha_procesamiento": datetime.now(timezone.utc)
                    }
                }
            )
            
        finally:
            # Limpiar archivo temporal
            if os.path.exists(ruta_tmp):
                os.remove(ruta_tmp)
                
    except Exception as e:
        print(f"❌ Error transcribiendo audio {id_audio}: {str(e)}")
        # Actualizar estado a fallido
        await coleccion_audios.update_one(
            {"_id": id_audio},
            {
                "$set": {
                    "estado": "fallido",
                    "error": "No se pudo transcribir el audio",
                    "fecha_procesamiento": datetime.now(timezone.utc)
                }
            }
        )

# ==================== ENDPOINTS ====================

@app.get("/", tags=["General"])
async def raiz(datos_usuario: dict = Depends(verificar_token)):
    """Endpoint raíz del servicio"""
    return respuesta_ok({"servicio": "Project Parallel - Servicio de Audio", "version": "1.0.0", "estado": "funcionando"})

@app.get("/salud", tags=["General"])
async def verificar_salud():
    """Verificación de salud del servicio"""
    try:
        # Verificar MongoDB
        await bd.command("ping")
        
        return respuesta_ok({"estado": "saludable", "mongodb": "ok", "modelo_whisper": "cargado"})
    except Exception as e:
        print(f"❌ Salud: {e}")
        raise HTTPException(status_code=503, detail="Servicio no saludable")

@app.post("/api/v1/audio/subir", tags=["Audio"])
async def subir_audio(
    tareas_fondo: BackgroundTasks,
    archivo: UploadFile = File(..., description="Archivo de audio (WAV recomendado)"),
    datos_usuario: dict = Depends(verificar_token)
):
    """Subir archivo de audio y activar transcripción automática"""
    
    id_usuario = id_usuario_de(datos_usuario)

    tipo_contenido = (archivo.content_type or "").split(";")[0].strip().lower()
    if not tipo_contenido.startswith("audio/"):
        raise HTTPException(
            status_code=400,
            detail="El archivo debe ser de tipo audio"
        )

    nombre_archivo = nombre_archivo_seguro(archivo.filename)
    if os.path.splitext(nombre_archivo)[1].lower() not in EXTENSIONES_AUDIO:
        raise HTTPException(status_code=400, detail="Formato de audio no soportado")
    
    contenido = await leer_con_limite(archivo, MAX_BYTES_AUDIO)
    
    if len(contenido) == 0:
        raise HTTPException(status_code=400, detail="Archivo vacío")

    if not parece_audio(contenido[:12]):
        raise HTTPException(status_code=400, detail="El contenido no corresponde a un audio válido")
    
    # Generar ID único
    id_audio = str(uuid.uuid4())
    
    id_archivo = await guardar_archivo(contenido, nombre_archivo, tipo_contenido)
    
    # Crear documento en MongoDB
    doc_audio = {
        "_id": id_audio,
        "id_usuario": id_usuario,
        "usuario": datos_usuario.get("usuario"),
        "nombre_archivo_original": nombre_archivo,
        "id_archivo": id_archivo,
        "tamano_bytes": len(contenido),
        "tipo_contenido": tipo_contenido,
        "estado": "pendiente",
        "transcripcion": None,
        "fecha_creacion": datetime.now(timezone.utc),
        "fecha_procesamiento": None,
        "error": None
    }
    
    try:
        await coleccion_audios.insert_one(doc_audio)
    except Exception:
        await eliminar_archivo(id_archivo)
        raise
    
    # Activar transcripción en segundo plano
    tareas_fondo.add_task(transcribir_audio, id_audio)
    
    return RespuestaSubidaAudio(
        id_audio=id_audio,
        estado="pendiente",
        mensaje="Audio subido exitosamente. Transcripción en progreso."
    )

@app.get("/api/v1/audio/{id_audio}/estado", tags=["Audio"])
async def obtener_estado_audio(
    id_audio: str,
    datos_usuario: dict = Depends(verificar_token)
):
    """Obtener estado de transcripción del audio"""
    
    doc_audio = await coleccion_audios.find_one({"_id": id_audio})
    
    if not doc_audio:
        raise HTTPException(status_code=404, detail="Audio no encontrado")
    
    # Verificar que el usuario sea dueño del audio
    if doc_audio["id_usuario"] != id_usuario_de(datos_usuario):
        raise HTTPException(status_code=403, detail="No autorizado para ver este audio")
    
    transcripcion_raw = doc_audio.get("transcripcion_raw")
    tokens_muestra = None
    if isinstance(transcripcion_raw, str) and transcripcion_raw.strip():
        tokens_muestra = transcripcion_raw.strip().split()[:20]

    return respuesta_ok({"id_audio": doc_audio["_id"], "estado": doc_audio["estado"], "transcripcion": doc_audio.get("transcripcion"), "duracion_segundos": doc_audio.get("duracion_segundos"), "fecha_creacion": doc_audio["fecha_creacion"].isoformat() if doc_audio.get("fecha_creacion") else None, "fecha_procesamiento": doc_audio.get("fecha_procesamiento").isoformat() if doc_audio.get("fecha_procesamiento") else None, "error": doc_audio.get("error"), "transcripcion_raw": transcripcion_raw, "tokens_muestra": tokens_muestra})

@app.get("/api/v1/audio/{id_audio}/descargar", tags=["Audio"])
async def descargar_audio(
    id_audio: str,
    datos_usuario: dict = Depends(verificar_token)
):
    """Descargar archivo de audio original"""
    
    doc_audio = await coleccion_audios.find_one({"_id": id_audio})
    
    if not doc_audio:
        raise HTTPException(status_code=404, detail="Audio no encontrado")
    
    # Verificar permisos
    if doc_audio["id_usuario"] != id_usuario_de(datos_usuario):
        raise HTTPException(status_code=403, detail="No autorizado")
    
    bytes_audio = await obtener_archivo(doc_audio["id_archivo"])
    
    return StreamingResponse(
        io.BytesIO(bytes_audio),
        media_type=doc_audio.get("tipo_contenido", "audio/wav"),
        headers={
            "Content-Disposition": f'attachment; filename="{nombre_archivo_seguro(doc_audio.get("nombre_archivo_original"))}"',
            "X-Content-Type-Options": "nosniff",
        }
    )

@app.delete("/api/v1/audio/{id_audio}", tags=["Audio"])
async def eliminar_audio(
    id_audio: str,
    datos_usuario: dict = Depends(verificar_token)
):
    """Eliminar archivo de audio y metadata"""
    
    doc_audio = await coleccion_audios.find_one({"_id": id_audio})
    
    if not doc_audio:
        raise HTTPException(status_code=404, detail="Audio no encontrado")
    
    # Verificar permisos
    if doc_audio["id_usuario"] != id_usuario_de(datos_usuario):
        raise HTTPException(status_code=403, detail="No autorizado")
    
    await eliminar_archivo(doc_audio["id_archivo"])
    
    # Eliminar de MongoDB
    await coleccion_audios.delete_one({"_id": id_audio})
    
    return respuesta_ok({}, "Audio eliminado exitosamente")

@app.get("/api/v1/audio/usuario/listar", tags=["Audio"])
async def listar_audios_usuario(
    limite: int = Query(50, ge=1, le=200),
    datos_usuario: dict = Depends(verificar_token)
):
    """Listar todos los audios del usuario actual"""
    
    id_usuario = id_usuario_de(datos_usuario)
    
    cursor = coleccion_audios.find(
        {"id_usuario": id_usuario}
    ).sort("fecha_creacion", -1).limit(limite)
    
    audios = await cursor.to_list(length=limite)
    
    return respuesta_ok({"total": len(audios), "audios": [
            {
                "id_audio": a["_id"],
                "nombre_archivo": a["nombre_archivo_original"],
                "estado": a["estado"],
                "fecha_creacion": a["fecha_creacion"],
                "tiene_transcripcion": a.get("transcripcion") is not None
            }
            for a in audios
        ]
    })

# ==================== EJECUCIÓN ====================
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8003)
