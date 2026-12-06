from src.api import error
from src.core import session


def entry(request=None, response=None, body=None) -> dict:
    """Текущее состояние набора пользователя: вызывается при загрузке страницы."""
    if not session.has_dataset():
        return error("no_dataset")

    return session.view(boost_flags=True)
