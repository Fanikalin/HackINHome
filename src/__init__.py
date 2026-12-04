from .api import execute_endpoint
from fastapi import FastAPI, Response
import mimetypes

resources_path = "src/resources"
app = FastAPI()

@app.get("/")
async def root():
    return "Здесь будет web-морда"

@app.post("/api/{endpoint:path}")
async def api_endpoint(endpoint: str, data: dict):
    if not endpoint:
        return {"error": "no_endpoint"}
    try:
        response = execute_endpoint(endpoint, None, None, data)
        return response
    except ValueError as e:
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
