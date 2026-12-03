
# ConVive API

Backend de ConVive desarrollado con FastAPI, SQLAlchemy y YugabyteDB (YSQL).

## Puesta en marcha local

1. Crear y activar el entorno virtual:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   ```

2. Instalar dependencias:

   ```powershell
   pip install -r requirements.txt
   ```

3. Configurar las variables de entorno en `.env`:
   - DB_HOST
   - DB_PORT
   - DB_NAME
   - DB_USER
   - DB_PASSWORD
   - DB_SSLROOTCERT

4. Comprobar la conexión:

   ```powershell
   python -m app.check_db
   ```

5. Iniciar la API:

   ```powershell
   uvicorn app.main:app --reload
   ```

Documentación interactiva: http://localhost:8000/docs

## Base de datos

La aplicación utiliza YugabyteDB mediante el protocolo PostgreSQL (YSQL).

Las fotografías y los documentos PDF se almacenan en directorios del sistema de archivos configurados mediante UPLOADS_DIR y PRIVATE_DOCS_DIR.
