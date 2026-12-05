import contextvars
import json
import os
import threading
import uuid
from enum import Enum
from typing import Any

from .validation import (
    MAX_MATERIALS,
    MAX_REQUESTS,
)


class Status(str, Enum):
    RESERVED = "reserved"
    PENDING = "pending"
    CANCELLED = "cancelled"


class LimitExceeded(Exception):
    """Превышен лимит набора данных: code — ключ сообщения об ошибке."""

    def __init__(self, code: str, **params) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


class RestoreImpossible(Exception):
    """Резерв нельзя восстановить: заявке не хватает материалов."""

    def __init__(self, request_id: str) -> None:
        super().__init__(request_id)
        self.request_id = request_id


def sort_key(request: dict) -> tuple[int, str]:
    return (request["priority"], request["id"])


def merge_stock_fields(data: Any) -> Any:
    """Объединяет остатки из полей 'stock' и 'free_stock'.

    Оба поля равнозначны; если материал указан в обоих, количества
    суммируются. В сохранённом наборе остаётся только 'stock'.
    """
    if not isinstance(data, dict):
        return data

    merged: dict[str, int] = {}
    found = False
    for field in ("stock", "free_stock"):
        stock = data.get(field)
        if not isinstance(stock, dict):
            continue
        found = True
        for code, qty in stock.items():
            merged[code] = merged.get(code, 0) + qty
    if not found:
        return data

    normalized = dict(data)
    normalized["stock"] = merged
    normalized.pop("free_stock", None)
    return normalized


def minimum_cover(
    deficit: dict[str, int],
    candidates: list[tuple[str, dict[str, int]]],
) -> list[str] | None:
    """Минимальный набор резервов, покрывающий дефицит по материалам.

    Возвращает id отменяемых заявок или None, если покрыть дефицит нельзя.
    При одинаковом количестве предпочитает набор с меньшим суммарным объёмом,
    чтобы не освобождать лишние материалы.
    """
    if not deficit:
        return []

    filtered: list[tuple[str, dict[str, int]]] = []
    costs: list[int] = []
    for request_id, items in candidates:
        gain = {
            code: qty
            for code, qty in items.items()
            if code in deficit and qty > 0
        }
        if gain:
            filtered.append((request_id, gain))
            costs.append(sum(items.values()))
    if not filtered:
        return None

    total: dict[str, int] = {}
    for _, gain in filtered:
        for code, qty in gain.items():
            total[code] = total.get(code, 0) + qty
    if any(total.get(code, 0) < qty for code, qty in deficit.items()):
        return None

    count = len(filtered)

    def freed_cost(indices: list[int]) -> int:
        return sum(costs[index] for index in indices)

    # Жадное решение задаёт верхнюю границу, дальше ищем строго лучше.
    remaining = dict(deficit)
    picked: list[int] = []
    unused = list(range(count))
    while remaining:
        best_index = max(
            unused,
            key=lambda index: (
                sum(
                    min(qty, remaining.get(code, 0))
                    for code, qty in filtered[index][1].items()
                ),
                -costs[index],
            ),
        )
        gain = filtered[best_index][1]
        for code, qty in gain.items():
            if code in remaining:
                remaining[code] -= qty
                if remaining[code] <= 0:
                    del remaining[code]
        picked.append(best_index)
        unused.remove(best_index)

    best = list(picked)
    best_cost = freed_cost(best)

    # Суффиксные суммы и максимумы по каждому материалу — для отсечений.
    suffix: list[dict[str, int]] = [dict() for _ in range(count + 1)]
    suffix_max: list[dict[str, int]] = [dict() for _ in range(count + 1)]
    for index in range(count - 1, -1, -1):
        suffix[index] = dict(suffix[index + 1])
        suffix_max[index] = dict(suffix_max[index + 1])
        for code, qty in filtered[index][1].items():
            suffix[index][code] = suffix[index].get(code, 0) + qty
            suffix_max[index][code] = max(suffix_max[index].get(code, 0), qty)

    nodes = 0
    node_limit = 200_000

    def search(
        start: int,
        rem: dict[str, int],
        chosen: list[int],
        chosen_cost: int,
    ) -> None:
        nonlocal best, best_cost, nodes
        nodes += 1
        if nodes > node_limit:
            return
        if not rem:
            better = len(chosen) < len(best) or (
                len(chosen) == len(best)
                and (
                    chosen_cost < best_cost
                    or (chosen_cost == best_cost and chosen < best)
                )
            )
            if better:
                best = list(chosen)
                best_cost = chosen_cost
            return
        if len(chosen) >= len(best):
            return
        for code, qty in rem.items():
            if suffix[start].get(code, 0) < qty:
                return
        lower_bound = 1
        for code, qty in rem.items():
            max_gain = suffix_max[start].get(code, 0)
            if max_gain <= 0:
                return
            need = (qty + max_gain - 1) // max_gain
            if need > lower_bound:
                lower_bound = need
        if len(chosen) + lower_bound > len(best):
            return

        for index in range(start, count):
            gain = filtered[index][1]
            new_rem: dict[str, int] = {}
            for code, qty in rem.items():
                left = qty - gain.get(code, 0)
                if left > 0:
                    new_rem[code] = left
            if len(new_rem) == len(rem) and all(
                gain.get(code, 0) == 0 for code in rem
            ):
                continue
            chosen.append(index)
            search(
                index + 1,
                new_rem,
                chosen,
                chosen_cost + costs[index],
            )
            chosen.pop()
            if nodes > node_limit:
                return

    search(0, dict(deficit), [], 0)
    return [filtered[index][0] for index in best]


class Session:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._dataset = None
        self._free: dict[str, int] = {}
        self._reserved: dict[str, dict[str, int]] = {}
        self._deficits: dict[str, dict[str, int]] = {}
        self._cancelled: set[str] = set()
        # восстановленные резервы получают материалы вне очереди и сохраняются
        # на диск, чтобы состояние не менялось после перезагрузки
        self._forced: list[str] = []

    def has_dataset(self) -> bool:
        with self._lock:
            return self._dataset is not None

    def load(self, data: Any) -> dict:
        with self._lock:
            self._dataset = merge_stock_fields(data)
            self._cancelled = set()
            self._forced = []
            self.allocate()
            return self.view()

    def _compute_allocation(
        self,
        excluded: frozenset[str] = frozenset(),
        cancelled: set[str] | frozenset[str] | None = None,
        forced: list[str] | None = None,
    ) -> tuple[
        dict[str, int],
        dict[str, dict[str, int]],
        dict[str, dict[str, int]],
    ]:
        dataset = self._dataset
        if dataset is None:
            raise ValueError()

        # отменённые заявки не участвуют в распределении до новой загрузки
        # набора; они также не считаются ожидающими и не получают дефицит
        if cancelled is None:
            cancelled = self._cancelled
        excluded = frozenset(excluded) | frozenset(cancelled)
        if forced is None:
            forced = self._forced

        requests_by_id = {
            request["id"]: request for request in dataset["requests"]
        }
        forced_ids = {
            request_id for request_id in forced if request_id not in excluded
        }

        free: dict[str, int] = dict(dataset["stock"])
        for request in dataset["requests"]:
            for code in request["items"]:
                free.setdefault(code, 0)

        reserved: dict[str, dict[str, int]] = {}
        pending: set[str] = set()

        # восстановленные заявки получают материалы до обычной очереди
        for request_id in forced:
            if request_id not in forced_ids:
                continue
            request = requests_by_id.get(request_id)
            if request is None:
                continue
            items = request["items"]
            if all(free[code] >= qty for code, qty in items.items()):
                for code, qty in items.items():
                    free[code] -= qty
                reserved[request_id] = dict(items)
            else:
                pending.add(request_id)

        for request in sorted(dataset["requests"], key=sort_key):
            request_id = request["id"]
            items = request["items"]
            if request_id in excluded or request_id in forced_ids:
                continue
            if all(free[code] >= qty for code, qty in items.items()):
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
        return free, reserved, deficits

    def allocate(self, excluded: frozenset[str] = frozenset()) -> None:
        self._free, self._reserved, self._deficits = self._compute_allocation(
            excluded
        )

    def cancel(self, request_id: str) -> dict:
        with self._lock:
            if self._dataset is None:
                raise ValueError()
            known_ids = {request["id"] for request in self._dataset["requests"]}
            if request_id not in known_ids:
                raise KeyError(request_id)
            if request_id not in self._reserved:
                raise ValueError(request_id)

            self._cancelled.add(request_id)
            self._forced = [
                forced_id for forced_id in self._forced if forced_id != request_id
            ]
            self.allocate()
            return {"cancelled": request_id, **self.view()}

    def restore_plan(self, request_id: str) -> list[str]:
        """Минимальный набор активных резервов, нужный для восстановления.

        Дефицит считается относительно текущих свободных остатков: отменять
        резервы, которые не освобождают нужные материалы, не нужно.
        """
        with self._lock:
            if self._dataset is None:
                raise ValueError()
            request = next(
                (
                    entry
                    for entry in self._dataset["requests"]
                    if entry["id"] == request_id
                ),
                None,
            )
            if request is None:
                raise KeyError(request_id)
            if request_id not in self._cancelled:
                raise ValueError(request_id)

            target_items = request["items"]
            deficit = {
                code: qty - self._free.get(code, 0)
                for code, qty in target_items.items()
                if qty > self._free.get(code, 0)
            }
            if not deficit:
                return []

            priorities = {
                entry["id"]: entry["priority"]
                for entry in self._dataset["requests"]
            }
            candidates = [
                (reserved_id, dict(items))
                for reserved_id, items in self._reserved.items()
                if reserved_id != request_id
            ]
            # Сначала рассматриваем менее важные резервы (больший приоритет),
            # чтобы при равном количестве не отменять высокоприоритетные.
            candidates.sort(
                key=lambda item: (-priorities.get(item[0], 0), item[0])
            )
            plan = minimum_cover(deficit, candidates)
            if plan is None:
                raise RestoreImpossible(request_id)
            return plan

    def restore(self, request_id: str) -> dict:
        with self._lock:
            plan = self.restore_plan(request_id)
            next_cancelled = (self._cancelled - {request_id}) | set(plan)
            next_forced = [
                forced_id
                for forced_id in self._forced
                if forced_id not in next_cancelled and forced_id != request_id
            ]
            next_forced.append(request_id)
            free, reserved, deficits = self._compute_allocation(
                cancelled=next_cancelled,
                forced=next_forced,
            )
            if request_id not in reserved:
                raise RestoreImpossible(request_id)
            self._cancelled = next_cancelled
            self._forced = next_forced
            self._free = free
            self._reserved = reserved
            self._deficits = deficits
            return {
                "restored": request_id,
                "cancelled": plan,
                **self.view(),
            }

    def request_detail(self, request_id: str) -> dict:
        with self._lock:
            for entry in self.view()["requests"]:
                if entry["id"] == request_id:
                    return entry
            raise KeyError(request_id)

    def material_codes(self) -> set[str]:
        dataset = self._dataset or {"stock": {}, "requests": []}
        codes = set(dataset["stock"])
        for request in dataset["requests"]:
            codes.update(request["items"])
        return codes

    def add_request(self, request: dict) -> dict:
        with self._lock:
            if self._dataset is None:
                self._dataset = {"stock": {}, "requests": []}
            if any(item["id"] == request["id"] for item in self._dataset["requests"]):
                raise KeyError(request["id"])
            if len(self._dataset["requests"]) >= MAX_REQUESTS:
                raise LimitExceeded(
                    "too_many_requests",
                    count=len(self._dataset["requests"]),
                )
            codes = self.material_codes()
            new_codes = set(request["items"]) - codes
            if len(codes) + len(new_codes) > MAX_MATERIALS:
                raise LimitExceeded(
                    "too_many_materials",
                    count=len(codes) + len(new_codes),
                )
            self._dataset["requests"].append(request)
            self.allocate()
            return self.view()

    def add_stock(self, code: str, qty: int) -> dict:
        with self._lock:
            if self._dataset is None:
                self._dataset = {"stock": {}, "requests": []}
            codes = self.material_codes()
            if code not in codes and len(codes) >= MAX_MATERIALS:
                raise LimitExceeded("too_many_materials", count=len(codes) + 1)
            stock = dict(self._dataset["stock"])
            stock[code] = stock.get(code, 0) + qty
            self._dataset["stock"] = dict(sorted(stock.items()))
            self.allocate()
            return self.view()

    def set_stock(self, code: str, qty: int, new_code: str | None = None) -> dict:
        """Редактирует ресурс: новое количество и/или код (с переносом в заявках)."""
        with self._lock:
            if self._dataset is None:
                raise KeyError(code)
            stock = dict(self._dataset["stock"])
            if code not in stock:
                raise KeyError(code)
            target = new_code if new_code else code
            if new_code and new_code != code:
                if new_code in stock:
                    raise ValueError(new_code)
                del stock[code]
                stock[target] = qty
                for request in self._dataset["requests"]:
                    if code in request["items"]:
                        items = dict(request["items"])
                        amount = items.pop(code)
                        items[target] = items.get(target, 0) + amount
                        request["items"] = dict(sorted(items.items()))
            else:
                stock[code] = qty
            self._dataset["stock"] = dict(sorted(stock.items()))
            self.allocate()
            return self.view()

    def view(self) -> dict:
        with self._lock:
            if self._dataset is None:
                raise ValueError()

            payload: list[dict] = []
            reserved_count = 0
            cancelled_count = 0
            for request in sorted(self._dataset["requests"], key=sort_key):
                request_id = request["id"]
                if request_id in self._cancelled:
                    status = Status.CANCELLED
                    cancelled_count += 1
                elif request_id in self._reserved:
                    status = Status.RESERVED
                    reserved_count += 1
                else:
                    status = Status.PENDING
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
                "stock": dict(sorted(self._dataset["stock"].items())),
                "requests": payload,
                "free_stock": dict(sorted(self._free.items())),
                "summary": {
                    "total": len(payload),
                    "reserved": reserved_count,
                    "pending": len(payload) - reserved_count - cancelled_count,
                    "cancelled": cancelled_count,
                },
            }

    def export(self) -> dict:
        with self._lock:
            return {
                "stock": dict(self._dataset["stock"]),
                **self.view(),
            }


class SessionStore:
    """Наборы данных пользователей: у каждого подключения свой Session.

    Сессии сохраняются на диск (data/sessions.json) и переживают рестарт сервера.
    """

    def __init__(self, path: str = os.path.join("data", "sessions.json")) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        self._path = path
        self._load()

    def get(self, session_id: str) -> Session:
        with self._lock:
            if session_id not in self._sessions:
                self._sessions[session_id] = Session()
            return self._sessions[session_id]

    def save(self) -> None:
        """Атомарно пишет на диск наборы данных всех пользователей."""
        with self._lock:
            payload = {}
            for sid, sess in self._sessions.items():
                dataset = getattr(sess, "_dataset", None)
                if dataset is not None:
                    payload[sid] = {
                        "dataset": dataset,
                        "cancelled": sorted(getattr(sess, "_cancelled", set())),
                        "forced": list(getattr(sess, "_forced", [])),
                    }

        directory = os.path.dirname(self._path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = f"{self._path}.tmp"
        with open(tmp, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)
        os.replace(tmp, self._path)

    def _load(self) -> None:
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, encoding="utf-8") as file:
                payload = json.load(file)
        except (json.JSONDecodeError, OSError):
            return
        for sid, entry in payload.items():
            sess = Session()
            if isinstance(entry, dict) and "dataset" in entry:
                sess.load(entry["dataset"])
                sess._cancelled = set(entry.get("cancelled", []))
                sess._forced = list(entry.get("forced", []))
                # пересчёт: отменённые исключаются, восстановленные идут первыми
                sess.allocate()
            else:
                # старый формат: в файле лежал «сырой» набор
                sess.load(entry)
            self._sessions[sid] = sess


store = SessionStore()

# id текущего пользователя; без куки (тесты, прямой вызов) — общий "default"
current_session_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "current_session_id",
    default="default",
)


class SessionProxy:
    """Проксирует доступ к Session текущего пользователя (sid задаётся в src)."""

    def __getattr__(self, name: str):
        return getattr(store.get(current_session_id.get()), name)


session = SessionProxy()
