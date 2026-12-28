import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from pathlib import Path

from settings import Metric


NUMBERS = {
    "views": "Просмотры карточки",
    "orders": "Заказы",
    "units": "Продано штук",
    "revenue": "Выручка",
    "returned": "Возвращено штук",
    "refunds": "Сумма возвратов",
    "cost": "Себестоимость",
    "fees": "Комиссии",
    "shipping": "Логистика",
    "other": "Прочие расходы",
    "impressions": "Показы рекламы",
    "clicks": "Клики по рекламе",
    "ads": "Расходы на рекламу",
    "ad_orders": "Заказы с рекламы",
    "ad_revenue": "Выручка с рекламы",
    "stock": "Остаток на конец дня",
    "hours": "Часы в наличии",
    "lead": "Срок поставки в днях",
    "incoming": "Штук в ближайшей поставке",
}
REQUIRED = {"Дата", "Артикул", "Товар", "Заказы", "Выручка", "Остаток на конец дня"}
REQUIRED_VALUES = {"orders", "revenue", "stock"}
FINANCE_FIELDS = {
    "revenue": "Выручка",
    "refunds": "Возвраты",
    "cost": "Себестоимость",
    "fees": "Комиссии",
    "shipping": "Логистика",
    "other": "Прочие расходы",
    "ads": "Расходы на рекламу",
}


@dataclass(frozen=True)
class Period:
    start: date
    end: date

    def includes(self, day: date) -> bool:
        return self.start <= day <= self.end

    def label(self) -> str:
        if self.start == self.end:
            return f"{self.start:%d.%m.%Y}"
        return f"{self.start:%d.%m.%Y} — {self.end:%d.%m.%Y}"


@dataclass(frozen=True)
class Selection:
    current: Period
    baseline: Period | None = None

    def __post_init__(self):
        if self.current.start > self.current.end:
            raise ValueError("Укажите начало периода перед его окончанием.")
        if self.baseline and not (
            self.baseline.start <= self.baseline.end < self.current.start
        ):
            raise ValueError("Период для сравнения должен закончиться до начала отчётного.")


@dataclass(frozen=True)
class SalesRow:
    day: date
    name: str
    category: str
    values: dict[str, int | None]
    delivery: date | None


@dataclass
class Totals:
    days: int = 0
    sums: Counter = field(default_factory=Counter)
    missing: set[str] = field(default_factory=set)
    latest: SalesRow | None = None

    def add(self, row: SalesRow) -> None:
        self.days += 1
        for key, value in row.values.items():
            if value is None:
                self.missing.add(key)
            else:
                self.sums[key] += value
        if self.latest is None or row.day > self.latest.day:
            self.latest = row

    def total(self, key: str) -> int | None:
        return self.sums[key] if self.days and key not in self.missing else None

    def daily(self, key: str) -> Fraction | None:
        return ratio(self.total(key), self.days)


@dataclass
class Dataset:
    current: dict[str, Totals] = field(default_factory=dict)
    baseline: dict[str, Totals] = field(default_factory=dict)
    dates: set[date] = field(default_factory=set)


@dataclass(frozen=True)
class Finding:
    key: str
    reason: str
    driver: str | None = None


@dataclass(frozen=True)
class ProductFindings:
    sku: str
    name: str
    category: str
    findings: list[Finding]


def read_csv(path: Path, selection: Selection | None = None) -> tuple[Period, Dataset]:
    data = Dataset()
    first = last = None
    seen: dict[str, set[int]] = defaultdict(set)
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = csv.DictReader(file)
        missing = REQUIRED.difference(rows.fieldnames or [])
        if missing:
            raise ValueError(f"В таблице не хватает столбцов: {', '.join(sorted(missing))}.")
        if len(set(rows.fieldnames)) != len(rows.fieldnames):
            raise ValueError("Заголовки столбцов не должны повторяться.")
        for line, row in enumerate(rows, start=2):
            if None in row:
                raise ValueError(f"Строка {line}: в ней больше полей, чем в заголовке.")
            sku = (row["Артикул"] or "").strip()
            name = (row["Товар"] or "").strip()
            category = (row.get("Категория") or "").strip()
            if not sku or not name or any(
                len(value) > 100 or not value.isprintable()
                for value in (sku, name, category) if value
            ):
                raise ValueError(f"Строка {line}: проверьте артикул, название и категорию.")
            try:
                day = date.fromisoformat(row["Дата"] or "")
                delivery = date.fromisoformat(row["Дата ближайшей поставки"]) if row.get(
                    "Дата ближайшей поставки"
                ) else None
            except ValueError:
                raise ValueError(f"Строка {line}: укажите дату в формате ГГГГ-ММ-ДД.") from None
            if day.toordinal() in seen[sku]:
                raise ValueError(f"Строка {line}: артикул уже указан на эту дату.")
            seen[sku].add(day.toordinal())
            first = day if first is None else min(day, first)
            last = day if last is None else max(day, last)

            values = {}
            for key, column in NUMBERS.items():
                raw = (row.get(column) or "").strip()
                try:
                    value = int(raw) if raw else None
                    if value is None and key in REQUIRED_VALUES:
                        raise ValueError
                    if value is not None and ((value < 0 and key != "cost") or (key == "hours" and value > 24)):
                        raise ValueError
                except ValueError:
                    raise ValueError(f"Строка {line}: проверьте число в столбце «{column}».") from None
                values[key] = value

            if selection is None:
                data.dates.add(day)
                continue
            if selection.current.includes(day):
                data.current.setdefault(sku, Totals()).add(SalesRow(day, name, category, values, delivery))
            elif selection.baseline and selection.baseline.includes(day):
                data.baseline.setdefault(sku, Totals()).add(SalesRow(day, name, category, values, delivery))

    if first is None:
        raise ValueError("В таблице нет данных о продажах.")
    bounds = Period(first, last)
    if selection:
        periods = [selection.current] + ([selection.baseline] if selection.baseline else [])
        if any(period.start < first or period.end > last for period in periods):
            raise ValueError(f"Выберите даты внутри выгрузки ({bounds.label()}).")
        if not data.current or (selection.baseline and not data.baseline):
            raise ValueError("В одном из выбранных периодов нет данных. Выберите другие даты.")
    return bounds, data


def ratio(numerator: int | None, denominator: int | None) -> Fraction | None:
    if numerator is None or not denominator:
        return None
    return Fraction(numerator, denominator)


def change(now: Fraction | None, before: Fraction | None) -> Fraction | None:
    if now is None or not before:
        return None
    return (now - before) / abs(before)


def number(value: Fraction | int, places: int = 1) -> str:
    if isinstance(value, int):
        return f"{value:,}".replace(",", " ")
    value_text = f"{float(value):,.{places}f}".rstrip("0").rstrip(".")
    return value_text.replace(",", " ").replace(".", ",")


def days(value: Fraction | int) -> str:
    formatted = number(value)
    if "," in formatted:
        return f"{formatted} дня"
    whole = int(formatted.replace(" ", ""))
    if 11 <= whole % 100 <= 14:
        word = "дней"
    elif whole % 10 == 1:
        word = "день"
    elif whole % 10 in {2, 3, 4}:
        word = "дня"
    else:
        word = "дней"
    return f"{formatted} {word}"


def transition(before: Fraction, now: Fraction, unit: str) -> str:
    if unit == "%":
        return f"{number(before)}% → {number(now)}%"
    return f"{number(before)} → {number(now)} {unit}".rstrip()


def profit(totals: Totals) -> int | None:
    values = [totals.total(key) for key in FINANCE_FIELDS]
    if None in values:
        return None
    return values[0] - sum(values[1:])


def demand_alerts(now: Totals, before: Totals, settings: dict[str, Metric]) -> list[Finding]:
    indicators = [
        ("orders", "Заказы", before.daily("orders"), now.daily("orders"), "в день", 1),
        ("traffic", "Просмотры карточки", before.daily("views"), now.daily("views"), "в день", 20),
        ("conversion", "Доля заказов от просмотров карточки",
         ratio(before.total("orders"), before.total("views")),
         ratio(now.total("orders"), now.total("views")), "%", 20),
        ("unit_revenue", "Выручка за единицу товара",
         ratio(before.total("revenue"), before.total("units")),
         ratio(now.total("revenue"), now.total("units")), "₽", 3),
    ]
    volumes = {"orders": "orders", "traffic": "views", "conversion": "views", "unit_revenue": "units"}
    findings = []
    for key, title, old, new, unit, minimum in indicators:
        delta = change(new, old)
        if (
            settings[key].enabled and delta is not None and delta * 100 <= -settings[key].threshold
            and (before.total(volumes[key]) or 0) >= minimum
            and (key in {"orders", "traffic"} or (now.total(volumes[key]) or 0) >= minimum)
        ):
            if unit == "%":
                old, new = old * 100, new * 100
            verb = "снизились" if key in {"orders", "traffic"} else "снизилась"
            findings.append(Finding(key, f"{title} {verb}: {transition(old, new, unit)} (на {number(-delta * 100)}%)."))
    return findings


def finance_alerts(now: Totals, before: Totals, settings: dict[str, Metric]) -> list[Finding]:
    findings = []
    net = profit(now)
    old_net = profit(before)
    if settings["loss"].enabled and net is not None and net < 0:
        costs = sorted(
            ((title, now.total(key)) for key, title in FINANCE_FIELDS.items() if key != "revenue" and now.total(key)),
            key=lambda item: item[1],
            reverse=True,
        )
        details = [
            f"Расходы и возвраты превысили выручку на {number(-net)} ₽.",
            f"Выручка: {number(now.total('revenue'))} ₽.",
        ]
        details.extend(f"{title}: {number(value)} ₽." for title, value in costs)
        findings.append(Finding("loss", "\n".join(details)))
    net_daily, old_daily = ratio(net, now.days), ratio(old_net, before.days)
    daily_orders, old_orders = now.daily("orders"), before.daily("orders")
    if (
        settings["profit_drop"].enabled and old_orders is not None and daily_orders > old_orders
        and net_daily is not None and old_daily is not None
        and old_daily - net_daily >= settings["profit_drop"].threshold
    ):
        if net_daily < 0 or old_daily < 0:
            result = "Финансовый результат после вычета возвратов и расходов из выручки снизился"
        else:
            result = "После вычета возвратов и расходов из выручки оставалось меньше денег"
        detail = (
            f"Заказов в день стало больше: {transition(old_orders, daily_orders, '')}.\n"
            f"{result}: {transition(old_daily, net_daily, '₽/день')}."
        )
        movements = {
            key: (before.daily(key), now.daily(key))
            for key in FINANCE_FIELDS
        }
        impacts = {
            key: (new - old if key == "revenue" else old - new)
            for key, (old, new) in movements.items()
        }
        driver = min(impacts, key=impacts.get)
        for key, (old, new) in movements.items():
            if old != new:
                detail += f"\n{FINANCE_FIELDS[key]}: {transition(old, new, '₽/день')}."
        findings.append(Finding("profit_drop", detail, driver))
    refunds, revenue = now.total("refunds"), now.total("revenue")
    share = ratio(refunds, revenue)
    if settings["returns"].enabled and refunds and (
        (revenue == 0) or (share is not None and share * 100 >= settings["returns"].threshold)
    ):
        text = f"Возвраты: {number(refunds)} ₽ при выручке {number(revenue)} ₽."
        if share is not None:
            text = f"Возвраты за период: {number(refunds)} ₽ ({number(share * 100)}% от выручки за тот же период)."
        returned = now.total("returned")
        if returned:
            text += f" Возвращено {number(returned)} шт."
        findings.append(Finding("returns", text))
    return findings


def ad_alerts(now: Totals, before: Totals, settings: dict[str, Metric]) -> list[Finding]:
    findings = []
    spend, orders, clicks = (now.total(key) for key in ("ads", "ad_orders", "clicks"))
    old_clicks = before.total("clicks")
    if settings["ad_empty"].enabled and spend is not None and spend >= settings["ad_empty"].threshold and orders == 0:
        findings.append(Finding("ad_empty", f"На рекламу потрачено {number(spend)} ₽, заказов с рекламы — 0."))
    old_cpc, cpc = ratio(before.total("ads"), old_clicks), ratio(spend, clicks)
    cpc_change = change(cpc, old_cpc)
    if (
        settings["ad_cpc"].enabled and (clicks or 0) >= 10 and (old_clicks or 0) >= 10
        and cpc_change is not None and cpc_change * 100 >= settings["ad_cpc"].threshold
    ):
        findings.append(Finding("ad_cpc", f"Цена рекламного клика выросла: {transition(old_cpc, cpc, '₽')}."))
    old_rate, rate = ratio(before.total("ad_orders"), old_clicks), ratio(orders, clicks)
    rate_change = change(rate, old_rate)
    if (
        settings["ad_conversion"].enabled and (clicks or 0) >= 10 and (old_clicks or 0) >= 10
        and rate_change is not None and rate_change * 100 <= -settings["ad_conversion"].threshold
        and not any(item.key == "ad_empty" for item in findings)
    ):
        findings.append(Finding(
            "ad_conversion", f"Доля заказов с рекламных кликов снизилась: "
                             f"{transition(old_rate * 100, rate * 100, '%')}."
        ))
    impressions, old_impressions = now.total("impressions"), before.total("impressions")
    ctr, old_ctr = ratio(clicks, impressions), ratio(old_clicks, old_impressions)
    ctr_change = change(ctr, old_ctr)
    if (
        settings["ad_ctr"].enabled and (impressions or 0) >= 100 and (old_impressions or 0) >= 100
        and ctr_change is not None and ctr_change * 100 <= -settings["ad_ctr"].threshold
    ):
        findings.append(Finding(
            "ad_ctr", f"Доля показов рекламы с кликом снизилась: {transition(old_ctr * 100, ctr * 100, '%')}."
        ))
    old_return = ratio(before.total("ad_revenue"), before.total("ads"))
    ad_return = ratio(now.total("ad_revenue"), spend)
    return_change = change(ad_return, old_return)
    if (
        settings["ad_roas"].enabled and (spend or 0) >= 100 and (before.total("ads") or 0) >= 100
        and return_change is not None and return_change * 100 <= -settings["ad_roas"].threshold
    ):
        findings.append(Finding(
            "ad_roas", f"Выручка с рекламы на каждый рубль расходов снизилась: "
            f"{transition(old_return, ad_return, '₽')}.\n"
            f"Выручка с рекламы в среднем за день: {transition(before.daily('ad_revenue'), 
                                                               now.daily('ad_revenue'), '₽/день')}.\n"
            f"Расходы на рекламу в среднем за день: {transition(before.daily('ads'), now.daily('ads'), '₽/день')}."
        ))
    return findings


def stock_alerts(now: Totals, last_day: date, settings: dict[str, Metric]) -> list[Finding]:
    findings = []
    available = now.daily("hours")
    if (settings["availability"].enabled and
            available is not None and 24 - available >= settings["availability"].threshold):
        findings.append(Finding("availability", f"Товар был недоступен в среднем {number(24 - available)} ч в день."))
    latest = now.latest
    if latest.day != last_day:
        return findings
    stock = latest.values["stock"]
    demand = now.daily("units")
    lead = latest.values["lead"]
    inbound = latest.values["incoming"]
    if settings["stockout"].enabled and stock == 0:
        detail = "На последний день выбранного периода товара не было в наличии."
        if latest.delivery and latest.delivery >= last_day:
            detail += f"\nПо таблице поставка запланирована через {days((latest.delivery - last_day).days)}."
        findings.append(Finding("stockout", detail))
    if demand:
        if latest.delivery and latest.delivery >= last_day:
            eta = (latest.delivery - last_day).days
        else:
            eta = lead
        coverage = stock / demand
        if settings["delivery"].enabled and eta is not None and coverage < eta + settings["delivery"].threshold:
            destination = (
                f"Поставка запланирована через {days(eta)}."
                if latest.delivery and latest.delivery >= last_day
                else f"Дата ближайшей поставки неизвестна, обычный срок поставки — {days(eta)}."
            )
            conclusion = (
                "Товар может закончиться раньше, чем придёт поставка."
                if coverage < eta
                else f"После даты поставки текущего запаса может не хватить ещё на {days(settings['delivery'].threshold)}, как задано в настройках."
            )
            findings.append(Finding(
                "delivery", f"На последний день выбранного периода товара оставалось примерно на {days(coverage)} продаж.\n"
                f"{destination}\n{conclusion}"
            ))
        if (
            settings["delivery_size"].enabled and latest.delivery and latest.delivery >= last_day
            and inbound is not None and lead
        ):
            days_to_delivery = (latest.delivery - last_day).days
            stock_after_delivery = max(0, stock - demand * days_to_delivery) + inbound
            if stock_after_delivery < demand * lead:
                findings.append(Finding(
                    "delivery_size", f"По расчёту после ближайшей поставки товара хватит "
                                     f"примерно на {days(stock_after_delivery / demand)} продаж.\n"
                    f"Новая поставка обычно занимает {days(lead)}, поэтому товар может закончиться до её прибытия."
                ))
        if settings["slow_stock"].enabled and coverage >= settings["slow_stock"].threshold:
            findings.append(Finding("slow_stock", f"На последний день выбранного периода осталось {number(stock)} шт. "
                                                  f"При средних продажах {number(demand)} шт. "
                                                  f"в день этого хватит примерно на {days(coverage)}.\n"
                                    f"Бот сообщает об остатке, которого хватит "
                                                  f"на {days(settings['slow_stock'].threshold)} или дольше."))
    elif settings["slow_stock"].enabled and demand == 0 and stock > 0 and now.days >= 3:
        findings.append(Finding("slow_stock", f"На последний день выбранного периода на складе оставалось {stock} шт.\n"
                                f"За {days(now.days)} с данными продаж не было."))
    return findings


def analyze(data: Dataset, selection: Selection, settings: dict[str, Metric]) -> list[ProductFindings]:
    products = []
    for sku, now in data.current.items():
        before = data.baseline.get(sku, Totals())
        findings = (
            demand_alerts(now, before, settings)
            + finance_alerts(now, before, settings)
            + ad_alerts(now, before, settings)
            + stock_alerts(now, selection.current.end, settings)
        )
        if findings:
            products.append(ProductFindings(sku, now.latest.name, now.latest.category, findings))
    return products
