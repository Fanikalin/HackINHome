endpoints = {
    "/v1/distribute": "src.api.v1.distribute",
    "/v1/edit": "src.api.v1.edit",
    "/v1/export": "src.api.v1.export",
    "/v1/messages": "src.api.v1.messages",
    "/v1/state": "src.api.v1.state",
    "/v1/upload": "src.api.v1.upload",
}


def error(code: str, /, **params) -> dict:
    if params:
        return {"error": code, "params": params}
    return {"error": code}


def get_endpoint_module(path: str):
    if path in endpoints:
        module_path = endpoints[path]
        module = __import__(module_path, fromlist=['entry'])
        return module
    return None


def execute_endpoint(path: str, request, response, body: dict):
    path = "/" + path.lstrip("/")
    module = get_endpoint_module(path)
    if module and hasattr(module, 'entry'):
        return module.entry(request, response, body)
    else:
        raise ValueError(f"No entry function found for endpoint: {path}")
