from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.openapi.utils import get_openapi
from .config import settings
from .errors import validation_exception_handler
from .storage import uploads_root
from .routers import admin, arrendador, auth, inquilino

app = FastAPI(title="ConVive API", version="0.1.0")
app.add_exception_handler(RequestValidationError, validation_exception_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(
        {
            settings.FRONTEND_URL,
            "https://convive-front.tonyquezada.com",
            "http://localhost:4200",
        }
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(inquilino.router)
app.include_router(arrendador.router)

# Fotos subidas por los arrendadores (la BD guarda rutas como /uploads/habitaciones/3/x.jpg).
app.mount("/uploads", StaticFiles(directory=uploads_root()), name="uploads")


@app.get("/health", tags=["health"])
def health():
    return {"status": "ok"}
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        routes=app.routes,
    )

    # Corregir la representación de los archivos para Swagger UI.
    schema_name = (
        "Body_upload_room_photos_arrendador_habitaciones__room_id__fotos_post"
    )

    upload_schema = openapi_schema["components"]["schemas"].get(schema_name)

    if upload_schema:
        upload_schema["properties"]["files"]["items"] = {
            "type": "string",
            "format": "binary",
        }

    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi