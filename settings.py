import json
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class Metric:
    threshold: int | None
    enabled: bool = True


# Название, единица измерения и значение при первом запуске.
METRICS = {
    "loss": ("Убыток после рекламы", "", None),
    "stockout": ("Товар закончился", "", None),
    "delivery": ("Запаса не хватит до поставки", " дн.", 0),
    "delivery_size": ("Малая поставка", "", None),
    "profit_drop": ("Заказов больше, результат хуже", " ₽/день", 100),
    "ad_empty": ("Реклама без заказов", " ₽", 300),
    "availability": ("Товар был недоступен", " ч/день", 4),
    "returns": ("Доля возвратов", "%", 8),
    "orders": ("Падение заказов", "%", 10),
    "traffic": ("Падение просмотров", "%", 20),
    "conversion": ("Падение конверсии карточки", "%", 15),
    "unit_revenue": ("Падение выручки за штуку", "%", 10),
    "ad_cpc": ("Рост цены рекламного клика", "%", 25),
    "ad_conversion": ("Падение конверсии рекламы", "%", 20),
    "ad_ctr": ("Падение доли кликов по рекламе", "%", 20),
    "ad_roas": ("Падение выручки с рекламы на рубль расходов", "%", 20),
    "slow_stock": ("Избыток запаса", " дн.", 45),
}
LIMITS = {
    "delivery": (0, 365), "profit_drop": (1, 1_000_000_000),
    "ad_empty": (1, 1_000_000_000), "availability": (1, 24),
    "returns": (1, 100), "orders": (1, 100), "traffic": (1, 100),
    "conversion": (1, 100), "unit_revenue": (1, 100), "ad_cpc": (1, 1000),
    "ad_conversion": (1, 100), "ad_ctr": (1, 100), "ad_roas": (1, 100), "slow_stock": (1, 3650),
}
DEFAULTS = {key: Metric(default) for key, (_, _, default) in METRICS.items()}


def valid_threshold(key: str, threshold: int | None) -> bool:
    if key not in LIMITS:
        return threshold is None
    low, high = LIMITS[key]
    return type(threshold) is int and low <= threshold <= high


def load_settings(folder: Path) -> dict[str, Metric]:
    try:
        raw = json.loads((folder / "настройки.json").read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError
        settings = DEFAULTS.copy()
        for key, (title, _, _) in METRICS.items():
            if title in raw:
                saved = raw[title]
                metric = Metric(saved["порог"], saved["включён"])
                if not valid_threshold(key, metric.threshold) or type(metric.enabled) is not bool:
                    raise ValueError
                settings[key] = metric
    except FileNotFoundError:
        return DEFAULTS.copy()
    except (ValueError, KeyError, TypeError):
        raise ValueError("Файл настроек повреждён. Нажмите «Сбросить настройки».") from None
    return settings


def save_settings(folder: Path, settings: dict[str, Metric]) -> None:
    data = {
        METRICS[key][0]: {"порог": metric.threshold, "включён": metric.enabled}
        for key, metric in settings.items()
    }
    with NamedTemporaryFile(dir=folder, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(folder / "настройки.json")
    finally:
        temporary.unlink(missing_ok=True)
