import contextvars
import json
import os
import threading
import uuid
from enum import Enum
from typing import Any

from .validation import (
    DEFAULT_TRANSFER_COST,
    MAIN_WAREHOUSE,
    MAX_MATERIALS,
    MAX_REQUESTS,
    MAX_WAREHOUSES,
    as_material_code,
    as_priority,
    as_stock_qty,
    is_int,
)


class Status(str, Enum):
    RESERVED = "reserved"
    PENDING = "pending"
    CANCELLED = "cancelled"
    # статус ожидающей заявки в выгрузке (формат эталонов жюри)
    WAITING = "waiting"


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


class BoostImpossible(Exception):
    """Повышение приоритета не меняет распределение (или приоритет уже 1)."""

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


def plan_cover(
    items: dict[str, int],
    free: dict[str, int],
    warehouse_free: dict[str, dict[str, int]],
    order: list[str],
) -> tuple[dict[str, int], dict[str, dict[str, int]]] | None:
    """Раскладка позиций по складам или None, если заявку не покрыть целиком.

    Сначала основной склад, остаток добирается с других складов в порядке
    возрастания стоимости перевозки (при равной стоимости — по имени).
    Пулы не изменяются: применение раскладки делает apply_cover.
    """
    main_take: dict[str, int] = {}
    for code, qty in items.items():
        take = min(qty, free.get(code, 0))
        if take > 0:
            main_take[code] = take

    remaining = {
        code: qty - main_take.get(code, 0)
        for code, qty in items.items()
        if qty - main_take.get(code, 0) > 0
    }
    warehouse_take: dict[str, dict[str, int]] = {}
    for code in sorted(remaining):
        need = remaining[code]
        for name in order:
            if need <= 0:
                break
            available = warehouse_free.get(name, {}).get(code, 0)
            take = min(need, available)
            if take > 0:
                warehouse_take.setdefault(name, {})[code] = take
                need -= take
        if need > 0:
            return None
    return main_take, warehouse_take


def apply_cover(
    free: dict[str, int],
    warehouse_free: dict[str, dict[str, int]],
    main_take: dict[str, int],
    warehouse_take: dict[str, dict[str, int]],
) -> dict[str, dict[str, int]]:
    """Списывает раскладку plan_cover с пулов и возвращает источники по кодам."""
    sources: dict[str, dict[str, int]] = {}
    for code, qty in main_take.items():
        free[code] = free.get(code, 0) - qty
        sources[code] = {MAIN_WAREHOUSE: qty}
    for name, codes in warehouse_take.items():
        pool = warehouse_free.setdefault(name, {})
        for code, qty in codes.items():
            pool[code] = pool.get(code, 0) - qty
            sources.setdefault(code, {})[name] = qty
    return sources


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
        # межскладской режим: другие склады набора (пусто, если их нет)
        self._warehouses: dict[str, dict[str, int]] = {}
        # тумблер «С других складов»: выключен — распределение только
        # по основному складу, как в односкладовом режиме
        self._warehouse_mode = False
        # приоритет склада: 1 — доставить проще всего (добор начинается с него)
        self._warehouse_priorities: dict[str, int] = {}
        # «склад не работает»: его сток недоступен для новых резервов
        self._disabled_warehouses: set[str] = set()
        # свободные остатки по складам: имя -> код -> количество
        self._warehouse_free: dict[str, dict[str, int]] = {}
        # откуда выдан резерв: заявка -> код -> склад -> количество
        self._sources: dict[str, dict[str, dict[str, int]]] = {}
        # восстановленные резервы получают материалы вне очереди и сохраняются
        # на диск, чтобы состояние не менялось после перезагрузки
        self._forced: list[str] = []

    def has_dataset(self) -> bool:
        with self._lock:
            return self._dataset is not None

    def _dataset_warehouses(
        self, dataset: dict
    ) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
        """Другие склады из набора: ({}, {}) без ключа warehouses или когда
        тумблер «С других складов» выключен (расчёт только по основному).

        Допустимые формы значения: «склад: остатки» или
        «склад: {"stock": {...}, "priority": n}» (n — насколько просто
        доставить ресурс, 1 — проще всего). Каноническая форма после
        валидации API — вторая; первая остаётся для старых сессий.
        Защищённая нормализация на случай прямой загрузки без валидации API:
        некорректные записи пропускаются, имя MAIN зарезервировано основным
        складом.
        """
        if not self._warehouse_mode:
            return {}, {}
        raw = dataset.get("warehouses")
        if not isinstance(raw, dict):
            return {}, {}
        warehouses: dict[str, dict[str, int]] = {}
        priorities: dict[str, int] = {}
        for name, entry in raw.items():
            if not isinstance(name, str) or not name.strip():
                continue
            key = name.strip()
            if key == MAIN_WAREHOUSE or key in warehouses:
                continue
            stock, priority = self._warehouse_entry(entry)
            if stock is None:
                continue
            warehouses[key] = stock
            priorities[key] = priority
        return warehouses, priorities

    @staticmethod
    def _warehouse_entry(entry) -> tuple[dict[str, int] | None, int]:
        """Разбирает запись склада: остатки + приоритет (дефолт 1)."""
        default_priority = 1
        if isinstance(entry, dict) and isinstance(entry.get("stock"), dict):
            stock: dict[str, int] = {}
            for code, qty in entry["stock"].items():
                try:
                    stock[as_material_code(code)] = as_stock_qty(qty)
                except ValueError:
                    continue
            priority = entry.get("priority", default_priority)
            if not is_int(priority) or priority < 1:
                priority = default_priority
            return stock, priority
        if isinstance(entry, dict):
            stock = {}
            for code, qty in entry.items():
                try:
                    stock[as_material_code(code)] = as_stock_qty(qty)
                except ValueError:
                    continue
            return stock, default_priority
        return None, default_priority

    def _transfer_unit_costs(
        self, warehouses: dict[str, dict[str, int]]
    ) -> dict[str, int]:
        """Стоимость перевозки единицы со склада на основной склад.

        transfer_cost — плоский словарь «склад: стоимость» или матрица
        «склад: {склад-получатель: стоимость}»; для перевозок на основной
        склад в матрице используется ключ MAIN. Отсутствующее значение —
        дефолт, некорректное тоже (режим не должен падать).
        """
        costs: dict[str, int] = {}
        raw = (self._dataset or {}).get("transfer_cost")
        if not isinstance(raw, dict):
            return costs
        for name in warehouses:
            value = raw.get(name, DEFAULT_TRANSFER_COST)
            if isinstance(value, dict):
                value = value.get(MAIN_WAREHOUSE, DEFAULT_TRANSFER_COST)
            if not is_int(value) or value < 0:
                value = DEFAULT_TRANSFER_COST
            costs[name] = value
        return costs

    def _warehouse_order(
        self, warehouses: dict[str, dict[str, int]]
    ) -> list[str]:
        """Порядок добора: сначала склады с меньшим приоритетом (доставить
        проще), затем дешевле перевозка, при равенстве — по имени.
        «Не работающие» склады не участвуют в новых резервах.
        """
        costs = self._transfer_unit_costs(warehouses)
        return sorted(
            (
                name
                for name in warehouses
                if name not in self._disabled_warehouses
            ),
            key=lambda name: (
                self._warehouse_priorities.get(name, 1),
                costs.get(name, DEFAULT_TRANSFER_COST),
                name,
            ),
        )

    def _warehouse_extra(self, code: str) -> int:
        """Свободно кода материала на работающих других складах суммарно."""
        return sum(
            pool.get(code, 0)
            for name, pool in self._warehouse_free.items()
            if name not in self._disabled_warehouses
        )

    def _available(self, code: str) -> int:
        """Свободно кода материала с учётом всех складов набора."""
        return self._free.get(code, 0) + self._warehouse_extra(code)

    def load(self, data: Any) -> dict:
        with self._lock:
            self._dataset = merge_stock_fields(data)
            self._cancelled = set()
            self._forced = []
            self._disabled_warehouses = set()
            # импорт файла со складами включает тумблер, без складов — выключает
            self._warehouse_mode = bool(data.get("warehouses"))
            self.allocate()
            return self.view(boost_flags=True)

    def set_warehouse_mode(self, enabled: bool) -> dict:
        """Тумблер «С других складов»: выключен — расчёт только по основному
        складу (как в односкладовом режиме), включён — с другими складами."""
        with self._lock:
            if self._dataset is None:
                raise ValueError()
            self._warehouse_mode = bool(enabled)
            self.allocate()
            return self.view(boost_flags=True)

    def _compute_allocation(
        self,
        excluded: frozenset[str] = frozenset(),
        cancelled: set[str] | frozenset[str] | None = None,
        forced: list[str] | None = None,
    ) -> tuple[
        dict[str, int],
        dict[str, dict[str, int]],
        dict[str, dict[str, int]],
        dict[str, dict[str, int]],
        dict[str, dict[str, dict[str, int]]],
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

        warehouses, self._warehouse_priorities = self._dataset_warehouses(dataset)
        self._warehouses = warehouses
        warehouse_free = {name: dict(stock) for name, stock in warehouses.items()}
        order = self._warehouse_order(warehouses)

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
        sources: dict[str, dict[str, dict[str, int]]] = {}

        def try_reserve(request_id: str, items: dict[str, int]) -> None:
            """Резерв на всю заявку: основной склад, дефицит — с других складов."""
            planned = plan_cover(items, free, warehouse_free, order)
            if planned is None:
                pending.add(request_id)
                return
            main_take, warehouse_take = planned
            sources[request_id] = apply_cover(
                free, warehouse_free, main_take, warehouse_take
            )
            reserved[request_id] = dict(items)

        # восстановленные заявки получают материалы до обычной очереди
        for request_id in forced:
            if request_id not in forced_ids:
                continue
            request = requests_by_id.get(request_id)
            if request is None:
                continue
            try_reserve(request_id, request["items"])

        for request in sorted(dataset["requests"], key=sort_key):
            request_id = request["id"]
            if request_id in excluded or request_id in forced_ids:
                continue
            try_reserve(request_id, request["items"])

        # дефицит ожидающих: не хватает даже с учётом всех складов набора
        deficits: dict[str, dict[str, int]] = {}
        for request in dataset["requests"]:
            request_id = request["id"]
            if request_id not in pending:
                continue
            shortages = {}
            for code, qty in request["items"].items():
                available = free.get(code, 0) + sum(
                    pool.get(code, 0)
                    for name, pool in warehouse_free.items()
                    if name not in self._disabled_warehouses
                )
                if qty > available:
                    shortages[code] = qty - available
            deficits[request_id] = shortages
        return free, reserved, deficits, warehouse_free, sources

    def allocate(self, excluded: frozenset[str] = frozenset()) -> None:
        (
            self._free,
            self._reserved,
            self._deficits,
            self._warehouse_free,
            self._sources,
        ) = self._compute_allocation(excluded)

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
            # освободившиеся материалы возвращаются на склад-источник,
            # а выданные резервы других заявок сохраняются (требование ТЗ)
            sources = self._sources.pop(request_id, {})
            for code, qty in self._reserved.pop(request_id).items():
                by_location = sources.get(code) or {MAIN_WAREHOUSE: qty}
                main_part = by_location.get(MAIN_WAREHOUSE, 0)
                self._free[code] = self._free.get(code, 0) + main_part
                for location, part in by_location.items():
                    if location == MAIN_WAREHOUSE or part <= 0:
                        continue
                    pool = self._warehouse_free.setdefault(location, {})
                    pool[code] = pool.get(code, 0) + part
            self._redistribute()
            return {"cancelled": request_id, **self.view(boost_flags=True)}

    def _redistribute(self) -> None:
        """Раздаёт свободные остатки ожидающим, не трогая выданные резервы.

        Отмена запускает распределение только среди ожидающих заявок:
        восстановленные (forced) идут первыми, остальные — по приоритету и id.
        """
        by_id = {
            request["id"]: request for request in self._dataset["requests"]
        }
        waiting = {
            request_id
            for request_id in by_id
            if request_id not in self._reserved
            and request_id not in self._cancelled
        }
        forced = [
            request_id for request_id in self._forced if request_id in waiting
        ]
        order = forced + sorted(
            (request_id for request_id in waiting if request_id not in set(forced)),
            key=lambda request_id: sort_key(by_id[request_id]),
        )
        for request_id in order:
            items = by_id[request_id]["items"]
            planned = plan_cover(
                items,
                self._free,
                self._warehouse_free,
                self._warehouse_order(self._warehouses),
            )
            if planned is not None:
                main_take, warehouse_take = planned
                self._sources[request_id] = apply_cover(
                    self._free, self._warehouse_free, main_take, warehouse_take
                )
                self._reserved[request_id] = dict(items)
        self._sync_deficits()

    def _sync_free(self) -> None:
        """Свободный остаток основного склада = сток минус резервы-источники.

        Резерв мог быть частично выдан другими складами (межскладской режим):
        с основного склада списывается только его часть раскладки.
        """
        free: dict[str, int] = dict(self._dataset["stock"])
        for request in self._dataset["requests"]:
            for code in request["items"]:
                free.setdefault(code, 0)
        for request_id, items in self._reserved.items():
            by_code = self._sources.get(request_id) or {}
            for code, qty in items.items():
                by_location = by_code.get(code) or {MAIN_WAREHOUSE: qty}
                main_part = by_location.get(MAIN_WAREHOUSE, 0)
                free[code] = free.get(code, 0) - main_part
        self._free = free

    def _sync_warehouse_free(self) -> None:
        """Свободные остатки других складов: сток минус резервы-источники."""
        warehouse_free = {
            name: dict(stock) for name, stock in self._warehouses.items()
        }
        for by_code in self._sources.values():
            for code, by_location in by_code.items():
                for location, qty in by_location.items():
                    if location == MAIN_WAREHOUSE or qty <= 0:
                        continue
                    if location in warehouse_free:
                        pool = warehouse_free[location]
                        pool[code] = pool.get(code, 0) - qty
        self._warehouse_free = warehouse_free

    def _sync_deficits(self) -> None:
        """Дефициты ожидающих заявок относительно свободных остатков всех складов."""
        self._deficits = {
            request["id"]: {
                code: qty - self._available(code)
                for code, qty in request["items"].items()
                if qty > self._available(code)
            }
            for request in self._dataset["requests"]
            if request["id"] not in self._reserved
            and request["id"] not in self._cancelled
        }

    def restore_plan(self, request_id: str) -> list[str]:
        """Минимальный набор активных резервов, которые придётся вытеснить.

        Дефицит считается относительно текущих свободных остатков: вытеснять
        резервы, которые не освобождают нужные материалы, не нужно.
        Вытесненные заявки не отменяются, а переходят в ожидание.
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
                code: qty - self._available(code)
                for code, qty in target_items.items()
                if qty > self._available(code)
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
            # Вытесненные заявки не отменяются, а возвращаются в ожидание:
            # они продолжают участвовать в распределении и получат материалы,
            # когда те освободятся. Восстановленная заявка получает резерв
            # вне очереди (forced), поэтому ей ничего не нужно уступать.
            displaced = set(plan)
            next_cancelled = self._cancelled - {request_id}
            next_forced = [
                forced_id
                for forced_id in self._forced
                if forced_id != request_id and forced_id not in displaced
            ]
            next_forced.append(request_id)
            was_reserved = set(self._reserved)
            free, reserved, deficits, warehouse_free, sources = (
                self._compute_allocation(
                    cancelled=next_cancelled,
                    forced=next_forced,
                )
            )
            if request_id not in reserved:
                raise RestoreImpossible(request_id)
            self._cancelled = next_cancelled
            self._forced = next_forced
            self._free = free
            self._reserved = reserved
            self._deficits = deficits
            self._warehouse_free = warehouse_free
            self._sources = sources
            return {
                "restored": request_id,
                # кто именно лишился резерва: план мог включать заявку,
                # которая после перераспределения вернула себе материалы
                "displaced": sorted(was_reserved - set(reserved)),
                **self.view(boost_flags=True),
            }

    def _reserve_at(self, request_id: str, priority: int) -> bool:
        """Получит ли заявка резерв, если её приоритет станет равен priority.

        Симуляция останавливается на ходе самой заявки: раньше неё материалы
        расходуют только forced-резервы и заявки с более высоким приоритетом.
        Основной склад расходуется первым, дефицит добирается с других складов.
        """
        dataset = self._dataset
        if dataset is None:
            raise ValueError()
        warehouses, self._warehouse_priorities = self._dataset_warehouses(dataset)
        free: dict[str, int] = dict(dataset["stock"])
        warehouse_free = {name: dict(stock) for name, stock in warehouses.items()}
        order = self._warehouse_order(warehouses)
        for request in dataset["requests"]:
            for code in request["items"]:
                free.setdefault(code, 0)
        excluded = self._cancelled
        forced_ids = {
            forced_id for forced_id in self._forced if forced_id not in excluded
        }
        by_id = {request["id"]: request for request in dataset["requests"]}

        def try_reserve(items: dict[str, int]) -> bool:
            planned = plan_cover(items, free, warehouse_free, order)
            if planned is None:
                return False
            apply_cover(free, warehouse_free, *planned)
            return True

        for forced_id in self._forced:
            if forced_id not in forced_ids:
                continue
            items = by_id[forced_id]["items"]
            ok = try_reserve(items)
            if forced_id == request_id:
                return ok

        order_queue = sorted(
            dataset["requests"],
            key=lambda request: (
                priority if request["id"] == request_id else request["priority"],
                request["id"],
            ),
        )
        for request in order_queue:
            rid = request["id"]
            if rid in excluded or rid in forced_ids:
                continue
            ok = try_reserve(request["items"])
            if rid == request_id:
                return ok
        return False

    def boost_priority(self, request_id: str) -> dict:
        """Минимальное повышение приоритета, меняющее распределение материалов.

        Приоритет повышается на 1 шаг за шагом, пока заявка не получит резерв
        (раньше неё обрабатываются только более важные заявки, поэтому если
        резерв невозможен и при приоритете 1 — повышение ничего не меняет).
        После успеха приоритеты всех заявок нормализуются: если минимум > 1,
        из каждого вычитается (минимум - 1).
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
            if request_id in self._cancelled or request_id in self._reserved:
                raise ValueError(request_id)
            if request["priority"] <= 1:
                raise BoostImpossible(request_id)

            found = None
            for priority in range(request["priority"] - 1, 0, -1):
                if self._reserve_at(request_id, priority):
                    found = priority
                    break
            if found is None:
                raise BoostImpossible(request_id)

            request["priority"] = found
            minimum = min(entry["priority"] for entry in self._dataset["requests"])
            if minimum > 1:
                for entry in self._dataset["requests"]:
                    entry["priority"] -= minimum - 1
            self.allocate()
            return {
                "boosted": request_id,
                "priority": request["priority"],
                **self.view(boost_flags=True),
            }

    def edit_request(
        self,
        request_id: str,
        priority: int | None = None,
        items: dict[str, int] | None = None,
        new_id: str | None = None,
    ) -> dict:
        """Правка заявки: ID, приоритет и/или позиции; распределение пересчитывается."""
        with self._lock:
            if self._dataset is None:
                raise KeyError(request_id)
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
            if new_id is not None and new_id != request_id:
                if any(
                    entry["id"] == new_id
                    for entry in self._dataset["requests"]
                ):
                    raise ValueError(new_id)
                request["id"] = new_id
                if request_id in self._cancelled:
                    self._cancelled.remove(request_id)
                    self._cancelled.add(new_id)
                self._forced = [
                    new_id if forced_id == request_id else forced_id
                    for forced_id in self._forced
                ]
            if priority is not None:
                request["priority"] = priority
            if items is not None:
                stock = self._dataset["stock"]
                if len(set(stock) | set(items)) > MAX_MATERIALS:
                    raise LimitExceeded(
                        "too_many_materials", count=len(set(stock) | set(items))
                    )
                # неизвестные материалы создаются с нулевым остатком,
                # как и при добавлении заявки
                for code in set(items) - set(stock):
                    stock[code] = 0
                request["items"] = dict(sorted(items.items()))
            self.allocate()
            return self.view(boost_flags=True)

    def request_detail(self, request_id: str) -> dict:
        with self._lock:
            for entry in self.view()["requests"]:
                if entry["id"] == request_id:
                    return entry
            raise KeyError(request_id)

    def material_codes(self) -> set[str]:
        dataset = self._dataset or {"stock": {}, "requests": []}
        codes = set(dataset["stock"])
        for entry in (dataset.get("warehouses") or {}).values():
            stock, _ = self._warehouse_entry(entry)
            codes.update(stock or {})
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
            return self.view(boost_flags=True)

    def add_stock(self, code: str, qty: int) -> dict:
        with self._lock:
            if self._dataset is None:
                self._dataset = {"stock": {}, "requests": []}
            codes = self.material_codes()
            if code not in codes and len(codes) >= MAX_MATERIALS:
                raise LimitExceeded("too_many_materials", count=len(codes) + 1)
            stock = dict(self._dataset["stock"])
            stock[code] = stock.get(code, 0) + qty
            self._dataset["stock"] = stock
            self.allocate()
            return self.view(boost_flags=True)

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
                # код меняется на месте, порядок кодов склада сохраняется
                stock = {
                    (target if key == code else key): (qty if key == code else value)
                    for key, value in stock.items()
                }
                for request in self._dataset["requests"]:
                    if code in request["items"]:
                        items = dict(request["items"])
                        amount = items.pop(code)
                        items[target] = items.get(target, 0) + amount
                        request["items"] = dict(sorted(items.items()))
            else:
                stock[code] = qty
            self._dataset["stock"] = stock
            self.allocate()
            return self.view(boost_flags=True)

    # --- Управление складами: создание, ресурсы, приоритет и «работает/нет» ---

    def _warehouse_stock(self, warehouse: str) -> dict[str, int]:
        """Текущий сток склада из набора; KeyError, если склада нет."""
        entry = (self._dataset.get("warehouses") or {}).get(warehouse)
        if entry is None:
            raise KeyError(warehouse)
        stock, _ = self._warehouse_entry(entry)
        return stock or {}

    def _set_warehouse_stock(self, warehouse: str, stock: dict[str, int]) -> None:
        """Записывает сток склада в канонической форме, сохраняя приоритет."""
        _, priority = self._warehouse_entry(
            (self._dataset.get("warehouses") or {}).get(warehouse)
        )
        warehouses = dict(self._dataset.get("warehouses") or {})
        warehouses[warehouse] = {
            "priority": priority,
            "stock": dict(sorted(stock.items())),
        }
        self._dataset["warehouses"] = dict(sorted(warehouses.items()))

    def add_warehouse(self, name: str) -> dict:
        """Создаёт пустой склад с приоритетом 1 (доставка проще всех).

        Добавление склада включает тумблер «С других складов».
        """
        with self._lock:
            if self._dataset is None:
                self._dataset = {"stock": {}, "requests": []}
            warehouse = as_material_code(name)
            if warehouse == MAIN_WAREHOUSE:
                raise ValueError(warehouse)
            warehouses = dict(self._dataset.get("warehouses") or {})
            if warehouse in warehouses:
                raise KeyError(warehouse)
            if len(warehouses) >= MAX_WAREHOUSES:
                raise LimitExceeded(
                    "too_many_warehouses", count=len(warehouses)
                )
            warehouses[warehouse] = {"priority": 1, "stock": {}}
            self._dataset["warehouses"] = dict(sorted(warehouses.items()))
            self._warehouse_mode = True
            self.allocate()
            return self.view(boost_flags=True)

    def add_warehouse_stock(self, warehouse: str, code: str, qty: int) -> dict:
        """Добавляет (или увеличивает) ресурс на складе."""
        with self._lock:
            if self._dataset is None:
                raise KeyError(warehouse)
            material = as_material_code(code)
            stock = self._warehouse_stock(warehouse)
            codes = self.material_codes()
            if material not in codes and len(codes) >= MAX_MATERIALS:
                raise LimitExceeded("too_many_materials", count=len(codes) + 1)
            stock[material] = stock.get(material, 0) + as_stock_qty(qty)
            self._set_warehouse_stock(warehouse, stock)
            self.allocate()
            return self.view(boost_flags=True)

    def set_warehouse_stock(
        self,
        warehouse: str,
        code: str,
        qty: int,
        new_code: str | None = None,
    ) -> dict:
        """Правка ресурса склада: новое количество и/или код.

        Количество, сведённое к нулю, удаляет ресурс со склада
        (у основного склада нулевой остаток остаётся в наборе).
        """
        with self._lock:
            if self._dataset is None:
                raise KeyError(warehouse)
            material = as_material_code(code)
            stock = self._warehouse_stock(warehouse)
            if material not in stock:
                raise LookupError(code)
            amount = as_stock_qty(qty)
            if amount == 0:
                # удаление ресурса: сток сведён к нулю
                stock.pop(material)
                self._set_warehouse_stock(warehouse, stock)
                self.allocate()
                return self.view(boost_flags=True)
            target = as_material_code(new_code) if new_code else material
            if new_code and target != material:
                if target in stock:
                    raise ValueError(target)
                # код меняется на месте, порядок кодов склада сохраняется
                stock = {
                    (target if key == material else key): (
                        amount if key == material else value
                    )
                    for key, value in stock.items()
                }
            else:
                stock[material] = amount
            self._set_warehouse_stock(warehouse, stock)
            self.allocate()
            return self.view(boost_flags=True)

    def set_warehouse(
        self,
        warehouse: str,
        priority: int | None = None,
        enabled: bool | None = None,
    ) -> dict:
        """Приоритет склада (1 — доставить проще) и работает ли он.

        У «не работающего» склада сток недоступен для новых резервов;
        уже выданные резервы сохраняются, как и при отмене заявки.
        """
        with self._lock:
            if self._dataset is None:
                raise KeyError(warehouse)
            warehouses = dict(self._dataset.get("warehouses") or {})
            entry = warehouses.get(warehouse)
            if entry is None:
                raise KeyError(warehouse)
            stock, current = self._warehouse_entry(entry)
            if priority is not None:
                current = as_priority(priority)
            warehouses[warehouse] = {
                "priority": current,
                "stock": dict(sorted((stock or {}).items())),
            }
            self._dataset["warehouses"] = dict(sorted(warehouses.items()))
            if enabled is not None:
                if enabled:
                    self._disabled_warehouses.discard(warehouse)
                else:
                    self._disabled_warehouses.add(warehouse)
            # пересчёт как при правке основного склада: резервы, которые
            # нельзя обеспечить с работающих складов, уходят в ожидание
            self.allocate()
            return self.view(boost_flags=True)

    def delete_warehouse(self, name: str) -> dict:
        """Удаляет склад: резервы с его стоком пересчитываются заново."""
        with self._lock:
            if self._dataset is None:
                raise KeyError(name)
            warehouses = dict(self._dataset.get("warehouses") or {})
            if name not in warehouses:
                raise KeyError(name)
            warehouses.pop(name)
            self._dataset["warehouses"] = dict(sorted(warehouses.items()))
            self._disabled_warehouses.discard(name)
            self.allocate()
            return self.view(boost_flags=True)

    def rename_warehouse(self, name: str, new_name: str) -> dict:
        """Переименовывает склад; приоритет, сток и «работает» сохраняются."""
        with self._lock:
            if self._dataset is None:
                raise KeyError(name)
            warehouse = as_material_code(new_name)
            warehouses = dict(self._dataset.get("warehouses") or {})
            if name not in warehouses:
                raise KeyError(name)
            if warehouse == MAIN_WAREHOUSE:
                raise ValueError(warehouse)
            if warehouse != name and warehouse in warehouses:
                raise LookupError(warehouse)
            warehouses[warehouse] = warehouses.pop(name)
            self._dataset["warehouses"] = dict(sorted(warehouses.items()))
            if name in self._disabled_warehouses:
                self._disabled_warehouses.discard(name)
                self._disabled_warehouses.add(warehouse)
            self.allocate()
            return self.view(boost_flags=True)

    def delete_request(self, request_id: str) -> dict:
        """Удаляет заявку и пересчитывает распределение без неё."""
        with self._lock:
            if self._dataset is None:
                raise KeyError(request_id)
            requests = self._dataset.get("requests", [])
            remaining = [
                entry for entry in requests if entry.get("id") != request_id
            ]
            if len(remaining) == len(requests):
                raise KeyError(request_id)
            self._dataset["requests"] = remaining
            self._cancelled.discard(request_id)
            self._forced = [
                forced_id for forced_id in self._forced if forced_id != request_id
            ]
            self._reserved.pop(request_id, None)
            self._sources.pop(request_id, None)
            self.allocate()
            return self.view(boost_flags=True)

    def delete_stock(self, code: str) -> dict:
        """Удаляет ресурс из основного склада и складов набора."""
        with self._lock:
            if self._dataset is None:
                raise KeyError(code)
            stock = dict(self._dataset.get("stock") or {})
            if code not in stock:
                raise KeyError(code)
            del stock[code]
            self._dataset["stock"] = stock
            warehouses = self._dataset.get("warehouses")
            if isinstance(warehouses, dict):
                for entry in warehouses.values():
                    if not isinstance(entry, dict):
                        continue
                    if isinstance(entry.get("stock"), dict):
                        # каноническая форма: {"stock": {...}, "priority": n}
                        entry["stock"].pop(code, None)
                    else:
                        # старая форма: запись и есть сток
                        entry.pop(code, None)
            self.allocate()
            return self.view(boost_flags=True)

    def _transfer_plan(self) -> tuple[list[dict], int]:
        """План перемещений на основной склад: агрегат по складам-источникам."""
        plan: dict[str, dict[str, int]] = {}
        for by_code in self._sources.values():
            for code, by_location in by_code.items():
                for location, qty in by_location.items():
                    if location == MAIN_WAREHOUSE or qty <= 0:
                        continue
                    bucket = plan.setdefault(location, {})
                    bucket[code] = bucket.get(code, 0) + qty
        costs = self._transfer_unit_costs(self._warehouses)
        transfers: list[dict] = []
        total = 0
        for location in sorted(plan):
            items = dict(sorted(plan[location].items()))
            cost = sum(
                qty * costs.get(location, DEFAULT_TRANSFER_COST)
                for qty in items.values()
            )
            total += cost
            transfers.append(
                {
                    "from": location,
                    "to": MAIN_WAREHOUSE,
                    "items": items,
                    "cost": cost,
                }
            )
        return transfers, total

    def view(self, boost_flags: bool = False) -> dict:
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
                entry = {
                    "id": request_id,
                    "priority": request["priority"],
                    "items": dict(request["items"]),
                    "status": status.value,
                    "reserved": dict(self._reserved.get(request_id, {})),
                    "deficit": dict(self._deficits.get(request_id, {})),
                }
                if self._warehouses:
                    # откуда выдан резерв: разбивка по складам (аддитивно)
                    entry["sources"] = {
                        code: dict(locations)
                        for code, locations in self._sources.get(
                            request_id, {}
                        ).items()
                    }
                if boost_flags:
                    # кнопку «повысить приоритет» показываем только ожидающим,
                    # кому повышение реально может дать резерв
                    entry["can_boost"] = (
                        status is Status.PENDING
                        and request["priority"] > 1
                        and self._reserve_at(request_id, 1)
                    )
                payload.append(entry)

            result = {
                "stock": dict(self._dataset["stock"]),
                "requests": payload,
                "free_stock": dict(self._free),
                "summary": {
                    "total": len(payload),
                    "reserved": reserved_count,
                    "pending": len(payload) - reserved_count - cancelled_count,
                    "cancelled": cancelled_count,
                },
                # состояние тумблера «С других складов» (истина — расчёт
                # идёт с учётом других складов)
                "warehouse_mode": self._warehouse_mode,
            }
            if self._warehouses:
                # склады: сток, приоритет доставки (1 — проще всего)
                # и признак «работает»
                result["warehouses"] = {
                    name: {
                        "stock": dict(stock),
                        "priority": self._warehouse_priorities.get(name, 1),
                        "enabled": name not in self._disabled_warehouses,
                    }
                    for name, stock in self._warehouses.items()
                }
                result["warehouse_free"] = {
                    name: dict(pool)
                    for name, pool in self._warehouse_free.items()
                }
                # «всего» по материалам: основной склад плюс другие склады
                totals: dict[str, int] = dict(self._dataset["stock"])
                for stock in self._warehouses.values():
                    for code, qty in stock.items():
                        totals[code] = totals.get(code, 0) + qty
                result["stock_totals"] = totals
                costs = self._transfer_unit_costs(self._warehouses)
                result["transfer_costs"] = {
                    name: costs.get(name, DEFAULT_TRANSFER_COST)
                    for name in sorted(self._warehouses)
                }
                transfers, total = self._transfer_plan()
                result["transfers"] = transfers
                result["transfer_cost_total"] = total
            return result

    def export(self) -> dict:
        """Выгрузка результата в формате эталонов жюри (tests/expected).

        Только заявки (id, status, shortages) по возрастанию id и свободные
        остатки в порядке кодов склада. Ожидающая заявка — статус waiting.
        """
        with self._lock:
            if self._dataset is None:
                raise ValueError()
            requests = []
            for request in sorted(
                self._dataset["requests"], key=lambda entry: entry["id"]
            ):
                request_id = request["id"]
                if request_id in self._cancelled:
                    status = Status.CANCELLED
                    shortages: dict[str, int] = {}
                elif request_id in self._reserved:
                    status = Status.RESERVED
                    shortages = {}
                else:
                    status = Status.WAITING
                    shortages = dict(self._deficits.get(request_id, {}))
                requests.append(
                    {
                        "id": request_id,
                        "status": status.value,
                        "shortages": shortages,
                    }
                )
            return {
                "requests": requests,
                "free_stock": dict(self._free),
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
                        # выданные резервы: отмена сохраняет их, и перезагрузка
                        # не должна пересчитывать распределение заново
                        "reserved": dict(getattr(sess, "_reserved", {})),
                    }
                    sources = getattr(sess, "_sources", {})
                    if getattr(sess, "_warehouses", None) and sources:
                        # межскладской режим: раскладка резервов по складам
                        payload[sid]["sources"] = sources
                    disabled = sorted(getattr(sess, "_disabled_warehouses", set()))
                    if getattr(sess, "_warehouses", None) and disabled:
                        payload[sid]["disabled_warehouses"] = disabled
                    payload[sid]["warehouse_mode"] = bool(
                        getattr(sess, "_warehouse_mode", False)
                    )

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
                sess._dataset = entry["dataset"]
                sess._cancelled = set(entry.get("cancelled", []))
                sess._forced = list(entry.get("forced", []))
                # режим восстанавливается до разбора складов
                sess._warehouse_mode = entry.get(
                    "warehouse_mode", bool(entry["dataset"].get("warehouses"))
                )
                sess._warehouses, sess._warehouse_priorities = (
                    sess._dataset_warehouses(sess._dataset)
                )
                saved_disabled = entry.get("disabled_warehouses")
                if isinstance(saved_disabled, list):
                    known_wh = set(sess._warehouses)
                    sess._disabled_warehouses = {
                        name for name in saved_disabled if name in known_wh
                    }
                saved_reserved = entry.get("reserved")
                saved_sources = entry.get("sources")
                if isinstance(saved_reserved, dict) and (
                    not sess._warehouses or isinstance(saved_sources, dict)
                ):
                    # точное восстановление выданных резервов без пересчёта
                    known = {
                        request["id"] for request in sess._dataset["requests"]
                    }
                    sess._reserved = {
                        request_id: dict(items)
                        for request_id, items in saved_reserved.items()
                        if request_id in known
                        and request_id not in sess._cancelled
                    }
                    if sess._warehouses and isinstance(saved_sources, dict):
                        sess._sources = {
                            request_id: {
                                code: dict(locations)
                                for code, locations in by_code.items()
                            }
                            for request_id, by_code in saved_sources.items()
                            if request_id in sess._reserved
                        }
                    sess._sync_free()
                    sess._sync_warehouse_free()
                    sess._sync_deficits()
                else:
                    # старый формат без резервов (или без раскладки по складам):
                    # пересчёт распределения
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
