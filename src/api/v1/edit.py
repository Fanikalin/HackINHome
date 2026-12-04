from src.api import error
from src.core import session


def entry(request=None, response=None, body=None) -> dict:
    if not session.has_dataset():
        return error("no_dataset")

    request_id = body.get("request_id") if isinstance(body, dict) else None
    if not request_id:
        return error("missing_request_id")

    try:
        return session.cancel(str(request_id))
    except KeyError as exc:
        return error("unknown_request", request_id=exc.args[0])
    except ValueError as exc:
        return error("no_reservation", request_id=exc.args[0])
