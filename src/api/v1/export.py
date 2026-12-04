from src.api import error
from src.core import session


def entry(request=None, response=None, body=None) -> dict:
    if not session.has_dataset():
        return error("no_dataset")

    return session.export()
