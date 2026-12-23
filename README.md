<h1 align="center">Project Parallel</h1>
<p align="center"><strong>Historias clínicas para ambulancias con microservicios, dictado por voz e IA</strong></p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-20232A?style=flat-square&logo=react&logoColor=61DAFB" alt="React">
  <img src="https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL">
  <img src="https://img.shields.io/badge/MongoDB-47A248?style=flat-square&logo=mongodb&logoColor=white" alt="MongoDB">
  <img src="https://img.shields.io/badge/Redis-DC382D?style=flat-square&logo=redis&logoColor=white" alt="Redis">
  <img src="https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker">
  <img src="https://img.shields.io/badge/Nginx-009639?style=flat-square&logo=nginx&logoColor=white" alt="Nginx">
</p>

---

Sistema para que el personal de ambulancia registre historias clínicas. Cuatro microservicios en FastAPI detrás de un gateway Nginx, con almacenamiento en PostgreSQL, MongoDB (los audios en GridFS) y Redis, y un frontend en React.

## Servicios

| Servicio | Puerto | Qué hace |
| --- | --- | --- |
| Autenticación | 8001 | Registro, inicio de sesión y tokens JWT |
| Historias | 8002 | Gestión de historias clínicas |
| Audio | 8003 | Grabación y transcripción de dictados |
| IA | 8004 | Análisis del texto con Gemini |
| Gateway Nginx | 80 | Punto de entrada único a los servicios |

## Estructura

| Carpeta | Contenido |
| --- | --- |
| `servicios/` | Los cuatro microservicios, cada uno con su Dockerfile |
| `frontend-app/` | Interfaz web en React, Vite y Tailwind |
| `nginx/` | Configuración del gateway |
| `monitoring/` | Prometheus y Grafana para `docker-compose.prod.yml` |
| `tests/` | Pruebas de los servicios con pytest |

## Cómo ejecutarlo

```bash
cp .env.example .env      # define contraseñas y la clave de Gemini
docker compose up -d
cd frontend-app && npm install && npm run dev
```

La guía completa, con verificación y solución de problemas, está en [INICIO_RAPIDO.md](INICIO_RAPIDO.md).

## Contacto

**Esteban Nieto** · [GitHub](https://github.com/esteban-nieto) · [LinkedIn](https://www.linkedin.com/in/esteban-nieto-84853234a)
