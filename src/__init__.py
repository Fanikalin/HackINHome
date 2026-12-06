from .api import execute_endpoint
from .core import current_session_id, store as session_store
from fastapi import Body, FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from typing import Any
import mimetypes
import os
import uuid

resources_path = "src/resources"
app = FastAPI()

COOKIE_NAME = "hih_session"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 дней


def bind_user_session(request: Request, response: Response) -> str:
    """Определяет id сессии: заголовок X-Session-Id > кука; newcomer'у выдаётся новая."""
    session_id = request.headers.get("X-Session-Id") or request.cookies.get(COOKIE_NAME)
    if not session_id:
        session_id = uuid.uuid4().hex
    if not request.cookies.get(COOKIE_NAME):
        response.set_cookie(
            COOKIE_NAME,
            session_id,
            max_age=COOKIE_MAX_AGE,
            samesite="lax",
        )
    current_session_id.set(session_id)
    return session_id


@app.get("/")
async def root():
    return RedirectResponse("/files/")


@app.post("/api/{endpoint:path}")
async def api_endpoint(
    endpoint: str,
    request: Request,
    response: Response,
    data: Any = Body(None),
):
    if not endpoint:
        return {"error": "no_endpoint"}
    bind_user_session(request, response)
    try:
        result = execute_endpoint(endpoint, request, response, data)
    except ValueError as e:
        return {"error": str(e)}
    # мутации набора сохраняются на диск: сессии переживают рестарт сервера
    normalized = "/" + endpoint.lstrip("/")
    if normalized in ("/v1/upload", "/v1/edit"):
        session_store.save()
    return result

@app.get("/files")
async def files_root():
    return RedirectResponse("/files/")

@app.get("/files/{file_path:path}")
async def files_endpoint(file_path: str):
    if ".." in file_path or file_path.startswith("/"):
        return {"error": "invalid_file_path"}
    fetch_path = f"{resources_path}/{file_path}"
    if os.path.isdir(fetch_path) or not file_path:
        fetch_path = f"{fetch_path.rstrip('/')}/index.html"
    try:
        with open(fetch_path, "rb") as file:
            content = file.read()
            media_type = mimetypes.guess_type(fetch_path)[0] or "application/octet-stream"
            return Response(
                content=content,
                media_type=media_type,
                headers={"Cache-Control": "no-cache"},
            )
    except FileNotFoundError:
        return {"error": "file_not_found"}
    except Exception as e:
        return {"error": str(e)}

@app.get("/file/{file_path:path}")
async def file_endpoint(file_path: str):
    if ".." in file_path or file_path.startswith("/"):
        return {"error": "invalid_file_path"}
    fetch_path = f"{resources_path}/{file_path}"
    try:
        with open(fetch_path, "rb") as file:
            content = file.read()
            media_type = mimetypes.guess_type(fetch_path)[0] or "application/octet-stream"
            return Response(
                content=content,
                media_type=media_type,
                headers={"Content-Disposition": f'attachment; filename="{file_path}"'},
            )
    except FileNotFoundError:
        return {"error": "file_not_found"}
    except Exception as e:
        return {"error": str(e)}
