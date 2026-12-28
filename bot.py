import csv
import os
import sys
from bisect import bisect_left
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from zlib import crc32

from analysis import Period, Selection, days, read_csv
from date_picker import button, calendar_screen, choose_day, review_selection, unpack, unpack_choices
from report import load_findings, render_report
from settings import DEFAULTS, LIMITS, METRICS, Metric, load_settings, save_settings, valid_threshold
from spreadsheets import SHEETS_PREFIX, excel_to_csv, sheets_to_csv
from telegram_api import MAX_DOWNLOAD_BYTES, MAX_MESSAGE_LENGTH, Telegram, TelegramError


KEYBOARD = {
    "inline_keyboard": [[{"text": "Получить сводку", "callback_data": "menu"}]],
}
MENU_KEYBOARD = {
    "inline_keyboard": [
        [{"text": "Выбрать даты для сводки", "callback_data": "сводка"}],
        [{"text": "Настроить проверки", "callback_data": "settings"}],
        [{"text": "Загрузить новую таблицу", "callback_data": "upload"}],
    ],
}
MAIN_MENU_KEYBOARD = {
    "keyboard": [[{"text": "Главное меню"}]],
    "resize_keyboard": True,
    "is_persistent": True,
}
HELP = (
    "Нажмите «Получить сводку» и выберите даты. "
    "Чтобы обновить данные, прикрепите Excel-файл или отправьте ссылку на Google Таблицу."
)

SETTING_DESCRIPTIONS = {
    "loss": "Расходы и возвраты превысили выручку.",
    "stockout": "На последний день сводки товара нет в наличии.",
    "delivery": "Бот оценит, на сколько дней хватит товара при текущих продажах. Предупреждение появится, "
                "если запаса не хватит до поставки и ещё на {days} после неё. Значение 0 означает, "
                "что достаточно запаса до дня поставки.",
    "delivery_size": "После ближайшей поставки товара может не хватить на обычный срок поставки.",
    "profit_drop": "По сравнению с предыдущим периодом заказов в день стало больше, а сумма, которая остаётся "
                   "после расходов в среднем за день, сократилась не менее чем на {value} ₽.",
    "ad_empty": "За выбранные дни на рекламу потрачено не менее {value} ₽, а заказов с неё нет.",
    "availability": "Товар был недоступен в среднем от {value} ч в день.",
    "returns": "За выбранные дни сумма возвратов достигла {value}% выручки. Бот также сообщит "
               "о возвратах при нулевой выручке.",
    "orders": "По сравнению с предыдущим периодом заказов в среднем за день стало меньше не менее чем на {value}%.",
    "traffic": "По сравнению с предыдущим периодом просмотров карточки в среднем за день стало меньше "
               "не менее чем на {value}%.",
    "conversion": "По сравнению с предыдущим периодом доля заказов от просмотров карточки снизилась "
                  "не менее чем на {value}%.",
    "unit_revenue": "По сравнению с предыдущим периодом средняя выручка за единицу товара снизилась "
                    "не менее чем на {value}%.",
    "ad_cpc": "По сравнению с предыдущим периодом цена рекламного клика выросла не менее чем на {value}%.",
    "ad_conversion": "По сравнению с предыдущим периодом доля заказов от рекламных кликов снизилась "
                     "не менее чем на {value}%.",
    "ad_ctr": "По сравнению с предыдущим периодом доля показов рекламы, после которых нажали на объявление, "
              "снизилась не менее чем на {value}%.",
    "ad_roas": "По сравнению с предыдущим периодом выручка с рекламы на каждый рубль расходов снизилась "
               "не менее чем на {value}%.",
    "slow_stock": "Текущего запаса хватит на {days} или дольше, либо продаж не было минимум три дня с данными.",
}


def current_source(folder: Path) -> Path:
    for path in (folder / "загрузка.csv", folder / "продажи.csv"):
        if path.exists():
            return path
    return Path(__file__).resolve().with_name("продажи.csv")


@lru_cache(maxsize=2)
def file_dates(path: Path, modified: int, size: int) -> tuple[date, ...]:
    _, data = read_csv(path)
    return tuple(sorted(data.dates))


def source_dates(folder: Path) -> tuple[date, ...]:
    path = current_source(folder)
    stats = path.stat()
    return file_dates(path, stats.st_mtime_ns, stats.st_size)


def revision(folder: Path, settings: dict[str, Metric]) -> str:
    path = current_source(folder)
    stats = path.stat()
    value = (path.name, stats.st_mtime_ns, stats.st_size, settings)
    return f"{crc32(repr(value).encode()):08x}"


def confirmation(folder: Path, settings: dict[str, Metric], selection: Selection) -> str:
    current = selection.current
    bounds = f"{current.start.isoformat()}:{current.end.isoformat()}"
    if selection.baseline:
        previous = selection.baseline
        bounds += f":{previous.start.isoformat()}:{previous.end.isoformat()}"
    return f"run:{revision(folder, settings)}:{bounds}"


def show_periods(api: Telegram, chat_id: int, folder: Path, notice: str = "") -> None:
    try:
        settings = load_settings(folder)
    except ValueError:
        show_settings(api, chat_id, folder)
        return
    dates = source_dates(folder)
    bounds = Period(dates[0], dates[-1])
    keyboard = [
        [button("Сравнить два периода", "compare")],
        [button("Посмотреть проблемы за период", "overview")],
        [button("В меню", "menu")],
    ]
    text = f"Даты в текущей таблице: {bounds.label()}.\n\nЧто вы хотите узнать?"
    if notice:
        text = f"{notice}\n\n{text}"
    api.send(chat_id, text, reply_markup={"inline_keyboard": keyboard})


def show_period_choices(api: Telegram, chat_id: int, folder: Path, compare: bool) -> None:
    dates = source_dates(folder)
    bounds = Period(dates[0], dates[-1])
    settings = load_settings(folder)
    keyboard = []
    if not compare:
        keyboard.append([button("За все даты из таблицы", confirmation(folder, settings, Selection(bounds)))])
    for days, label in ((1, "Сравнить последний день с предыдущим"), (7, "Сравнить последние 7 дней с предыдущими")):
        if compare and (bounds.end - bounds.start).days + 1 >= 2 * days:
            start = bounds.end - timedelta(days=days - 1)
            current = Period(start, bounds.end)
            previous = Period(start - timedelta(days=days), start - timedelta(days=1))
            index = bisect_left(dates, previous.start)
            if dates[index] <= previous.end:
                keyboard.append([button(label, confirmation(folder, settings, Selection(current, previous)))])
    keyboard.extend([
        [button("Выбрать даты", "compare_dates" if compare else "dates")],
        [button("Назад", "сводка")],
    ])
    if compare:
        text = "Выберите два периода, чтобы сравнить показатели. Сначала укажите более поздний период."
    else:
        text = "Выберите период. Бот покажет проблемы по данным за эти дни."
    api.send(chat_id, text, reply_markup={"inline_keyboard": keyboard})


def update_calendar(
    api: Telegram, chat_id: int, message_id: int, folder: Path, settings: dict[str, Metric],
    action: str, value: str,
) -> None:
    dates = source_dates(folder)
    stamp = revision(folder, settings)
    if action in {"dates", "compare_dates"}:
        calendar_stamp = f"c{stamp}" if action == "compare_dates" else stamp
        text, keyboard = calendar_screen(dates, calendar_stamp, ())
    else:
        expected, chosen, *options = value.split(":")
        comparing = expected == f"c{stamp}"
        if expected != stamp and not comparing:
            show_periods(api, chat_id, folder, "Таблица или настройки изменились. Выберите даты ещё раз.")
            return
        picked = unpack_choices(chosen)
        if action == "cal":
            text, keyboard = calendar_screen(dates, expected, picked, *options)
        else:
            picked = choose_day(dates, picked, unpack(options[0]))
            if len(picked) in {2, 4}:
                selection = review_selection(picked)
                if comparing and not selection.baseline:
                    text, keyboard = calendar_screen(dates, expected, picked)
                    api.call("editMessageText", {
                        "chat_id": chat_id, "message_id": message_id, "text": text,
                        "reply_markup": {"inline_keyboard": keyboard},
                    })
                    return
                text = f"Даты сводки: {selection.current.label()}."
                if selection.baseline:
                    text += f"\nДаты для сравнения: {selection.baseline.label()}."
                keyboard = [[button("Сформировать сводку", confirmation(folder, settings, selection))]]
                keyboard.append([button("Начать заново", "сводка")])
            else:
                text, keyboard = calendar_screen(dates, expected, picked)
    api.call("editMessageText", {
        "chat_id": chat_id, "message_id": message_id, "text": text,
        "reply_markup": {"inline_keyboard": keyboard},
    })


def show_settings(
    api: Telegram, chat_id: int, folder: Path, notice: str = "", *, page: int = 0, message_id: int | None = None,
) -> None:
    try:
        settings = load_settings(folder)
    except ValueError as error:
        api.send(
            chat_id, str(error),
            reply_markup={"inline_keyboard": [[button("Сбросить настройки", "reset")]]},
        )
        return

    entries = list(METRICS.items())
    page_count = (len(entries) + 4) // 5
    page = max(0, min(page, page_count - 1))
    text = [
        f"Что проверяет бот · {page + 1} из {page_count}",
        "Бот сообщит об этих ситуациях, если в таблице достаточно данных. "
        "Нажмите кнопку под списком, чтобы изменить значение или включить либо выключить проверку.",
    ]
    keyboard = []
    for key, (title, unit, _) in entries[page * 5:(page + 1) * 5]:
        metric = settings[key]
        if key == "unit_revenue":
            title = "Падение выручки за единицу товара"
        description = SETTING_DESCRIPTIONS[key].format(value=metric.threshold,
                                                       days=days(metric.threshold) if key in {"delivery",
                                                                                              "slow_stock"} else "")
        status = "Да" if metric.enabled else "Нет"
        lines = [f"• {title}", description, f"Включено: {status}."]
        if metric.threshold is not None:
            value = days(metric.threshold) if key in {"delivery", "slow_stock"} else f"{metric.threshold}{unit}"
            lines.append(f"Значение: {value}. Можно изменить.")
        text.append("\n".join(lines))
        keyboard.append([button(f"Изменить: {title.lower()}", f"edit:{key}")])

    navigation = []
    if page > 0:
        navigation.append(button("← Назад", f"settings:{page - 1}"))
    if page + 1 < page_count:
        navigation.append(button("Далее →", f"settings:{page + 1}"))
    if navigation:
        keyboard.append(navigation)
    keyboard.append([button("Сбросить настройки", "reset"), button("В меню", "menu")])
    message = "\n\n".join(text)
    if notice:
        message = f"{notice}\n\n{message}"
    markup = {"inline_keyboard": keyboard}
    if message_id is not None:
        api.call("editMessageText", {"chat_id": chat_id, "message_id": message_id,
                                     "text": message, "reply_markup": markup})
    else:
        api.send(chat_id, message, reply_markup=markup)


def send_briefing(
    api: Telegram, chat_id: int, source: Path, selection: Selection, settings: dict[str, Metric],
    *, folder: Path | None = None, page: int = 0, message_id: int | None = None,
) -> None:
    folder = folder if folder is not None else source.parent
    stamp = revision(folder, settings)
    findings = load_findings(source, selection, settings)
    header, *sections = render_report(selection, findings).split("\n\n")
    limit = MAX_MESSAGE_LENGTH - len(header) - 64
    pages = []
    current = []
    length = 0
    for section in sections:
        while len(section) > limit:
            if current:
                pages.append(current)
                current = []
                length = 0
            cut = section.rfind("\n", 0, limit + 1)
            if cut <= 0:
                cut = limit
            pages.append([section[:cut]])
            section = section[cut:].lstrip("\n")
        if current and (len(current) == 5 or length + 2 + len(section) > limit):
            pages.append(current)
            current = []
            length = 0
        current.append(section)
        length += len(section) + 2
    if current:
        pages.append(current)
    if not pages:
        pages.append([])

    page = max(0, min(page, len(pages) - 1))
    message = f"{header}\nСтраница {page + 1} из {len(pages)}"
    if pages[page]:
        message += "\n\n" + "\n\n".join(pages[page])
    previous = selection.baseline
    page_data = (
        f"page:{stamp}:{selection.current.start.isoformat()}:{selection.current.end.isoformat()}:"
        f"{previous.start.isoformat() if previous else ''}:{previous.end.isoformat() if previous else ''}"
    )
    navigation = []
    if page > 0:
        navigation.append(button("← Назад", f"{page_data}:{page - 1}"))
    if page + 1 < len(pages):
        navigation.append(button("Далее →", f"{page_data}:{page + 1}"))
    keyboard = [navigation] if navigation else []
    keyboard.extend(MENU_KEYBOARD["inline_keyboard"])
    markup = {"inline_keyboard": keyboard}
    if stamp != revision(folder, load_settings(folder)):
        show_periods(api, chat_id, folder, "Таблица или настройки изменились. Выберите даты ещё раз.")
        return
    if message_id is not None:
        api.call("editMessageText", {"chat_id": chat_id, "message_id": message_id,
                                     "text": message, "reply_markup": markup})
    else:
        api.send(chat_id, message, reply_markup=markup)


def accept_upload(api: Telegram, document: dict, folder: Path) -> None:
    suffix = Path(document.get("file_name", "")).suffix.lower()
    if suffix not in {".xlsx", ".xls", ".csv"}:
        raise ValueError("Прикрепите Excel-файл (.xlsx или .xls) или CSV.")
    if document.get("file_size", 0) > MAX_DOWNLOAD_BYTES:
        raise ValueError("Telegram позволяет боту скачать файл размером до 20 МБ.")

    with TemporaryDirectory(dir=folder) as temporary:
        incoming = Path(temporary) / f"файл{suffix}"
        try:
            with incoming.open("wb") as file:
                api.download(document["file_id"], file)
        except TelegramError:
            raise ValueError("Не удалось скачать таблицу. Отправьте её ещё раз.") from None
        candidate = incoming
        if suffix != ".csv":
            candidate = Path(temporary) / "таблица.csv"
            excel_to_csv(incoming, candidate)
        read_csv(candidate)
        candidate.replace(folder / "загрузка.csv")


def accept_sheet(link: str, folder: Path) -> None:
    with TemporaryDirectory(dir=folder) as temporary:
        candidate = Path(temporary) / "таблица.csv"
        sheets_to_csv(link, candidate)
        read_csv(candidate)
        candidate.replace(folder / "загрузка.csv")


def show_menu(api: Telegram, chat_id: int) -> None:
    api.send(
        chat_id,
        "Что вы хотите сделать?",
        reply_markup=MENU_KEYBOARD,
    )


def handle_callback(
    api: Telegram,
    chat_id: int,
    callback: dict,
    folder: Path,
    pending: dict[tuple[int, int], tuple[int, str]],
) -> None:
    api.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
    action, _, value = callback.get("data", "").partition(":")
    if action == "menu":
        show_menu(api, chat_id)
        return
    if action == "сводка":
        show_periods(api, chat_id, folder)
        return
    if action in {"compare", "overview"}:
        show_period_choices(api, chat_id, folder, action == "compare")
        return
    if action == "settings":
        if value.isascii() and value.isdigit():
            show_settings(api, chat_id, folder, page=int(value), message_id=callback.get(
                "message", {}).get("message_id"))
        else:
            show_settings(api, chat_id, folder)
        return
    if action == "upload":
        api.send(
            chat_id,
            "Чтобы отправить таблицу, нажмите на скрепку рядом с полем ввода сообщения "
            "и выберите файл Excel или CSV. Можно также отправить ссылку на Google Таблицу.",
            reply_markup={"inline_keyboard": [[button("В меню", "menu")]]},
        )
        return
    if action == "reset":
        pending.clear()
        save_settings(folder, DEFAULTS)
        show_settings(api, chat_id, folder, "Восстановлены настройки по умолчанию.")
        return

    settings = load_settings(folder)
    if action == "page":
        expected, start, end, previous_start, previous_end, page = value.split(":")
        if expected != revision(folder, settings):
            show_periods(api, chat_id, folder, "Таблица или настройки изменились. Выберите даты ещё раз.")
            return
        selection = Selection(
            Period(date.fromisoformat(start), date.fromisoformat(end)),
            Period(date.fromisoformat(previous_start), date.fromisoformat(previous_end)) if previous_start and
                                                                                            previous_end else None,
        )
        send_briefing(
            api, chat_id, current_source(folder), selection, settings,
            folder=folder, page=int(page), message_id=callback["message"]["message_id"],
        )
        return
    if action == "run":
        expected, start, end, *previous = value.split(":")
        if expected != revision(folder, settings):
            show_periods(api, chat_id, folder, "Таблица или настройки изменились. Выберите даты ещё раз.")
        elif any(metric.enabled for metric in settings.values()):
            selection = Selection(
                Period(datetime.fromisoformat(start).date(), datetime.fromisoformat(end).date()),
                Period(*(datetime.fromisoformat(day).date() for day in previous)) if previous else None,
            )
            send_briefing(api, chat_id, current_source(folder), selection, settings, folder=folder)
        else:
            show_settings(api, chat_id, folder, "Включите хотя бы один показатель.")
        return
    if action in {"dates", "compare_dates", "cal", "day"}:
        update_calendar(api, chat_id, callback["message"]["message_id"], folder, settings, action, value)
        return

    key, _, enabled = value.partition(":")
    if key not in METRICS:
        return
    title, unit, _ = METRICS[key]
    if key == "unit_revenue":
        title = "Падение выручки за единицу товара"
    metric = settings[key]
    settings_page = list(METRICS).index(key) // 5
    if action == "edit":
        label = "Выключить проверку" if metric.enabled else "Включить проверку"
        toggle = "off" if metric.enabled else "on"
        keyboard = [[button(label, f"toggle:{key}:{toggle}")], [button("Назад", f"settings:{settings_page}")]]
        if key in LIMITS:
            keyboard.insert(0, [button("Изменить значение", f"input:{key}")])
        state = "включена" if metric.enabled else "выключена"
        description = SETTING_DESCRIPTIONS[key].format(value=metric.threshold,
                                                       days=days(metric.threshold) if key in {"delivery",
                                                                                              "slow_stock"} else "")
        api.send(
            chat_id,
            f"{title}\n{description}\nПроверка {state}.",
            reply_markup={"inline_keyboard": keyboard},
        )
    elif action == "toggle" and enabled in {"on", "off"}:
        settings[key] = replace(metric, enabled=enabled == "on")
        save_settings(folder, settings)
        show_settings(api, chat_id, folder, page=settings_page)
    elif action == "input" and key in LIMITS:
        user = callback["from"]
        low, high = LIMITS[key]
        mention = f'<a href="tg://user?id={user["id"]}">Введите новое значение</a>'
        limits = f"от {low} до {days(high)}" if key in {"delivery", "slow_stock"} else f"от {low} до {high}{unit}"
        prompt = api.send(
            chat_id,
            f"{mention}. {title}, {limits}. Ответьте целым числом.",
            parse_mode="HTML",
            reply_markup={"force_reply": True, "selective": True},
        )
        pending[(chat_id, user["id"])] = (prompt["message_id"], key)


def handle_update(
    api: Telegram, update: dict, folder: Path, pending: dict[tuple[int, int], tuple[int, str]],
) -> None:
    callback = update.get("callback_query")
    message = callback.get("message", {}) if callback else update.get("message", {})
    chat_id = message.get("chat", {}).get("id")
    if chat_id is None:
        return

    try:
        if callback:
            handle_callback(api, chat_id, callback, folder, pending)
            return
        elif "document" in message:
            accept_upload(api, message["document"], folder)
            show_periods(api, chat_id, folder, "Таблица принята.")
            return
        else:
            text = message.get("text", "").strip()
            if text and text.split(maxsplit=1)[0].split("@", 1)[0] == "/start":
                api.send(chat_id, "Главное меню можно открыть кнопкой под полем ввода.",
                         reply_markup=MAIN_MENU_KEYBOARD)
                show_menu(api, chat_id)
                return
            if text == "Главное меню":
                show_menu(api, chat_id)
                return
            if text.startswith(SHEETS_PREFIX):
                accept_sheet(text, folder)
                show_periods(api, chat_id, folder, "Таблица принята.")
                return
            sender = (chat_id, message.get("from", {}).get("id"))
            edit = pending.get(sender)
            if edit and message.get("reply_to_message", {}).get("message_id") == edit[0]:
                key = edit[1]
                try:
                    threshold = int(text)
                except ValueError:
                    threshold = None
                if not valid_threshold(key, threshold):
                    low, high = LIMITS[key]
                    api.send(chat_id, f"Ответьте на сообщение бота целым числом от {low} до {high}.")
                    return
                settings = load_settings(folder)
                settings[key] = replace(settings[key], threshold=threshold)
                save_settings(folder, settings)
                del pending[sender]
                show_settings(api, chat_id, folder, "Новое значение сохранено.", page=list(METRICS).index(key) // 5)
                return
            reply = HELP
    except UnicodeError:
        reply = "Не удалось прочитать текст таблицы. Попробуйте отправить Excel-файл или CSV в кодировке UTF-8."
    except csv.Error:
        reply = "Не удалось прочитать строки таблицы. Проверьте файл и отправьте его снова."
    except ValueError as error:
        reply = str(error)
    except OSError:
        reply = "Не удалось прочитать или сохранить таблицу. Сообщите оператору бота."
    api.send(chat_id, reply, reply_markup=KEYBOARD)


def main() -> None:
    project = Path(__file__).resolve().parent
    folder = Path(os.environ.get("DEEP_SYNC_DATA_DIR") or project).resolve()
    try:
        api = Telegram.from_env()
        folder.mkdir(parents=True, exist_ok=True)
    except ValueError as error:
        raise SystemExit(f"Ошибка запуска. {error}") from None
    except OSError:
        raise SystemExit("Не удалось открыть папку с таблицей и настройками.") from None

    offset = 0
    pending: dict[tuple[int, int], tuple[int, str]] = {}
    print("Бот запущен. Откройте личный чат с ботом и отправьте /start.", flush=True)
    try:
        while True:
            try:
                updates = api.call(
                    "getUpdates",
                    {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                    timeout=35,
                )
            except TelegramError as error:
                if error.code in {400, 401, 404, 409}:
                    raise SystemExit(f"Не удалось получать сообщения. {error}") from None
                print(f"Связь с Telegram прервалась. {error}", file=sys.stderr)
                sleep(5)
                continue

            for update in updates:
                try:
                    handle_update(api, update, folder, pending)
                except TelegramError as error:
                    print(f"Не удалось ответить в чат. {error}", file=sys.stderr)
                offset = update["update_id"] + 1
    except KeyboardInterrupt:
        print("\nБот остановлен.")


if __name__ == "__main__":
    main()
