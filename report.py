from pathlib import Path

from analysis import Finding, ProductFindings, Selection, analyze, read_csv
from settings import DEFAULTS, Metric


# Порядок проверок определяет, какое действие идёт первым.
ADVICE = {
    "stockout": ("Уточнить поставку отсутствующих товаров", "Уточните, когда товар снова будет доступен к заказу."),
    "delivery": ("Проверить поставки до исчерпания запаса", "Проверьте срок пополнения и решите, нужно ли заказать "
                                                            "товар раньше или увеличить запас."),
    "loss": ("Сверить расходы у товаров с убытком", "Проверьте, какие из этих расходов можно сократить или "
                                                    "учесть в цене товара."),
    "delivery_size": ("Проверить объём ближайших поставок", "Уточните, можно ли увеличить ближайшую поставку "
                                                            "или ускорить следующую."),
    "profit_drop": ("Проверить, почему рост заказов не улучшил результат", "Проверьте, какие расходы можно сократить "
                                                                           "или учесть в цене товара."),
    "ad_empty": ("Разобраться с рекламой без заказов", "Проверьте доступность товара по рекламной ссылке "
                                                       "и отчёт по кампаниям."),
    "availability": ("Проверить часы отсутствия товара", "Уточните, когда товар исчезал из продажи и почему."),
    "returns": ("Проверить причины возвратов", "Посмотрите причины возвратов и проверьте описание товара."),
    "orders": ("Проверить товары с падением заказов", "Сверьте наличие, цену и изменения на карточке."),
    "traffic": ("Разобраться с падением просмотров", "Проверьте видимость карточки и источники переходов."),
    "conversion": ("Проверить конверсию карточек", "Проверьте цену, наличие и изменения на карточке."),
    "unit_revenue": ("Проверить выручку с единицы товара", "Сверьте цены и скидки в двух периодах."),
    "ad_cpc": ("Проверить рост цены рекламного клика", "Проверьте ставки и площадки, на которых подорожали клики."),
    "ad_conversion": ("Проверить падение конверсии рекламы", "Проверьте, какие объявления ведут на карточку "
                                                             "и можно ли там заказать товар."),
    "ad_ctr": ("Проверить объявления, по которым стали реже переходить", "Сверьте объявления и аудитории, "
                                                                         "по которым уменьшилась доля кликов."),
    "ad_roas": ("Проверить выручку с рубля рекламных расходов", "Проверьте выручку и расходы "
                                                                "по отдельным рекламным кампаниям."),
    "slow_stock": ("Проверить товары с избыточным запасом", "Учитывайте имеющийся запас "
                                                            "при следующем заказе поставщику."),
}


def load_findings(
    path: Path, selection: Selection, settings: dict[str, Metric] | None = None,
) -> list[ProductFindings]:
    _, dataset = read_csv(path, selection)
    return analyze(dataset, selection, settings if settings is not None else DEFAULTS)


def recommend(findings: list[Finding], primary: str) -> str:
    keys = {item.key for item in findings}
    if keys & {"stockout", "availability"} and primary in {"stockout", "availability", "orders",
                                                           "conversion", "ad_empty"}:
        if keys & {"ad_empty", "ad_conversion", "ad_roas"}:
            if "stockout" in keys:
                return "Проверьте, ведёт ли реклама на товар без остатка, и уточните дату пополнения."
            return "Сверьте время показа рекламы с часами, когда товар был доступен по ссылке."
        if primary in {"orders", "conversion"}:
            return "Начните с доступности товара. Сверьте часы отсутствия с изменением заказов."
    if primary == "profit_drop":
        if any(item.key == "profit_drop" and item.driver == "ads" for item in findings):
            return "Разберите рост рекламных расходов по кампаниям, прежде чем увеличивать бюджет."
    if primary == "orders":
        if "traffic" in keys and "conversion" in keys:
            return "Сначала проверьте, откуда исчезли просмотры, затем сравните конверсию по этим источникам."
        if "traffic" in keys:
            return ADVICE["traffic"][1]
        if "conversion" in keys:
            return ADVICE["conversion"][1]
    return ADVICE[primary][1]


def render_report(selection: Selection, products: list[ProductFindings]) -> str:
    title = f"Сводка · {selection.current.label()}"
    if selection.baseline:
        title += (f"\nСравнение с периодом {selection.baseline.label()}\nВ изменениях сначала указаны прежние значения, "
                  f"затем значения за период сводки.")
    else:
        title += "\nБез сравнения с другим периодом"
    title += (
        f"\nОстатки и сроки до поставки рассчитаны на последний день периода — {selection.current.end:%d.%m.%Y}. "
        "Количество дней продаж рассчитано по средним продажам за выбранный период."
    )
    if not products:
        return f"{title}\n\nТоваров, требующих внимания, нет."
    rank = {key: index for index, key in enumerate(ADVICE)}
    primary = {item.sku: min((f.key for f in item.findings), key=rank.get) for item in products}
    ordered = sorted(products, key=lambda item: (rank[primary[item.sku]], -len(item.findings), item.name, item.sku))
    sections = [
        f"{title}\nТоваров, требующих внимания: {len(ordered)}.",
    ]
    for item in ordered:
        name = f"{item.name} · {item.sku}"
        if item.category:
            name += f" · {item.category}"
        findings = sorted(item.findings, key=lambda finding: rank[finding.key])
        details = "\n".join(f"• {line}" for finding in findings for line in finding.reason.splitlines())
        action = recommend(findings, primary[item.sku])
        sections.append(f"{name}\n{details}\nЧто сделать: {action}")
    return "\n\n".join(sections)
