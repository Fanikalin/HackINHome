from src.api import error
from src.core import session


def entry(request=None, response=None, body=None) -> dict:
    if not session.has_dataset():
        return error("no_dataset")

    request_id = body.get("request_id") if isinstance(body, dict) else None

    if request_id:
        try:
            return session.request_detail(str(request_id))
        except KeyError as exc:
            return error("unknown_request", request_id=exc.args[0])

    return session.view(boost_flags=True)
