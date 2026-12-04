import threading
from enum import Enum
from typing import Any


class Status(str, Enum):
    RESERVED = "reserved"
    PENDING = "pending"


def sort_key(request: dict) -> tuple[int, str]:
    return (request["priority"], request["id"])


class Session:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._dataset = None
        self._free: dict[str, int] = {}
        self._reserved: dict[str, dict[str, int]] = {}
        self._deficits: dict[str, dict[str, int]] = {}

    def has_dataset(self) -> bool:
        with self._lock:
            return self._dataset is not None

    def load(self, data: Any) -> dict:
        with self._lock:
            self._dataset = data
            self.allocate()
            return self.view()

    def allocate(self, excluded: frozenset[str] = frozenset()) -> None:
        dataset = self._dataset
        if dataset is None:
            raise ValueError()

        free: dict[str, int] = dict(dataset["stock"])
        for request in dataset["requests"]:
            for code in request["items"]:
                free.setdefault(code, 0)

        reserved: dict[str, dict[str, int]] = {}
        pending: set[str] = set()

        for request in sorted(dataset["requests"], key=sort_key):
            request_id = request["id"]
            items = request["items"]
            if (
                request_id not in excluded
                and all(free[code] >= qty for code, qty in items.items())
            ):
                for code, qty in items.items():
                    free[code] -= qty
                reserved[request_id] = dict(items)
            else:
                pending.add(request_id)

        deficits: dict[str, dict[str, int]] = {
            request_id: {
                code: qty - free[code]
                for code, qty in request["items"].items()
                if qty > free[code]
            }
            for request in dataset["requests"]
            if (request_id := request["id"]) in pending
        }

        self._free = free
        self._reserved = reserved
        self._deficits = deficits

    def cancel(self, request_id: str) -> dict:
        with self._lock:
            if self._dataset is None:
                raise ValueError()
            known_ids = {request["id"] for request in self._dataset["requests"]}
            if request_id not in known_ids:
                raise KeyError(request_id)
            if request_id not in self._reserved:
                raise ValueError(request_id)

            del self._reserved[request_id]
            self.allocate(excluded=frozenset({request_id}))
            return {"cancelled": request_id, **self.view()}

    def request_detail(self, request_id: str) -> dict:
        with self._lock:
            for entry in self.view()["requests"]:
                if entry["id"] == request_id:
                    return entry
            raise KeyError(request_id)

    def view(self) -> dict:
        with self._lock:
            if self._dataset is None:
                raise ValueError()

            payload: list[dict] = []
            reserved_count = 0
            for request in sorted(self._dataset["requests"], key=sort_key):
                request_id = request["id"]
                status = Status.RESERVED if request_id in self._reserved else Status.PENDING
                reserved_count += status is Status.RESERVED
                payload.append(
                    {
                        "id": request_id,
                        "priority": request["priority"],
                        "items": dict(request["items"]),
                        "status": status.value,
                        "reserved": dict(self._reserved.get(request_id, {})),
                        "deficit": dict(self._deficits.get(request_id, {})),
                    }
                )

            return {
                "requests": payload,
                "free_stock": dict(sorted(self._free.items())),
                "summary": {
                    "total": len(payload),
                    "reserved": reserved_count,
                    "pending": len(payload) - reserved_count,
                },
            }

    def export(self) -> dict:
        with self._lock:
            return {
                "stock": dict(self._dataset["stock"]),
                **self.view(),
            }


session = Session()
