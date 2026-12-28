from bisect import bisect_left, bisect_right
from calendar import monthrange
from datetime import date

from analysis import Period, Selection


MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)
PROMPTS = (
    "Выберите первый день сводки.",
    "Выберите последний день сводки.",
    "Выберите первый день для сравнения.",
    "Выберите последний день для сравнения.",
)


def button(text: str, action: str) -> dict:
    return {"text": text, "callback_data": action}


def pack(day: date) -> str:
    return day.isoformat().replace("-", "")


def unpack(value: str) -> date:
    if len(value) != 8 or not value.isascii() or not value.isdigit():
        raise ValueError("Откройте календарь и выберите даты ещё раз.")
    return date(int(value[:4]), int(value[4:6]), int(value[6:]))


def unpack_choices(value: str) -> tuple[date, ...]:
    if len(value) not in {0, 8, 16, 24, 32}:
        raise ValueError("Откройте календарь и выберите даты ещё раз.")
    return tuple(unpack(value[index:index + 8]) for index in range(0, len(value), 8))


def cal_action(revision: str, picked: tuple[date, ...], view: str = "days", key: str = "") -> str:
    return f"cal:{revision}:{''.join(map(pack, picked))}:{view}:{key}"


def review_selection(picked: tuple[date, ...]) -> Selection:
    current = Period(picked[0], picked[1])
    return Selection(current, Period(picked[2], picked[3]) if len(picked) == 4 else None)


def eligible(dates: tuple[date, ...], picked: tuple[date, ...]) -> tuple[int, int]:
    if len(picked) == 4:
        raise ValueError("Уже выбраны оба периода. Начните выбор заново.")
    low = bisect_left(dates, picked[-1]) if len(picked) in {1, 3} else 0
    high = bisect_left(dates, picked[0]) if len(picked) >= 2 else len(dates)
    return low, high


def choose_day(dates: tuple[date, ...], picked: tuple[date, ...], day: date) -> tuple[date, ...]:
    low, high = eligible(dates, picked)
    index = bisect_left(dates, day, low, high)
    if index == high or dates[index] != day:
        raise ValueError("Эту дату нельзя выбрать. Откройте календарь ещё раз.")
    return (*picked, day)


def rows(buttons: list[dict], columns: int) -> list[list[dict]]:
    return [buttons[index:index + columns] for index in range(0, len(buttons), columns)]


def calendar_screen(
    dates: tuple[date, ...], revision: str, picked: tuple[date, ...],
    view: str = "days", key: str = "",
) -> tuple[str, list[list[dict]]]:
    low, high = eligible(dates, picked)
    if low >= high:
        raise ValueError("В таблице нет более ранних дат для сравнения.")
    chosen = "".join(map(pack, picked))
    text = PROMPTS[len(picked)]
    if len(picked) >= 2:
        text += f"\nДаты сводки: {review_selection(picked[:2]).current.label()}."
    if len(picked) in {1, 3}:
        text += f"\nПервый день — {picked[-1]:%d.%m.%Y}."
    if view == "years":
        years = range(dates[low].year, dates[high - 1].year + 1)
        available = []
        for year in years:
            index = bisect_left(dates, date(year, 1, 1), low, high)
            if index < high and dates[index].year == year:
                available.append(year)
        page = int(key) if key else (len(available) - 1) // 12
        if not 0 <= page <= (len(available) - 1) // 12:
            raise ValueError("Откройте календарь ещё раз.")
        keyboard = rows([
            button(str(year), cal_action(revision, picked, "months", str(year)))
            for year in available[page * 12:(page + 1) * 12]
        ], 4)
        navigation = []
        if page:
            navigation.append(button("‹", cal_action(revision, picked, "years", str(page - 1))))
        if (page + 1) * 12 < len(available):
            navigation.append(button("›", cal_action(revision, picked, "years", str(page + 1))))
        if navigation:
            keyboard.append(navigation)
        text += "\nВыберите год."
    elif view == "months":
        year = int(key)
        buttons = []
        for month, name in enumerate(MONTHS, start=1):
            index = bisect_left(dates, date(year, month, 1), low, high)
            if index < high and (dates[index].year, dates[index].month) == (year, month):
                buttons.append(button(name, cal_action(revision, picked, key=pack(dates[index]))))
        keyboard = rows(buttons, 3)
        keyboard.append([button("Другой год", cal_action(revision, picked, "years"))])
        text += f"\nВыберите месяц · {year}."
    else:
        cursor = unpack(key) if key else dates[low if len(picked) in {1, 3} else high - 1]
        year, month = cursor.year, cursor.month
        first = bisect_left(dates, date(year, month, 1), low, high)
        last = bisect_right(dates, date(year, month, monthrange(year, month)[1]), low, high)
        text += f"\n{MONTHS[month - 1]} {year}"
        keyboard = rows([
            button(f"{day.day:02}", f"day:{revision}:{chosen}:{pack(day)}")
            for day in dates[first:last]
        ], 7)
        navigation = []
        if first > low:
            navigation.append(button("‹ Месяц", cal_action(revision, picked, key=pack(dates[first - 1]))))
        if last < high:
            navigation.append(button("Месяц ›", cal_action(revision, picked, key=pack(dates[last]))))
        if navigation:
            keyboard.append(navigation)
        keyboard.append([
            button("Другой месяц", cal_action(revision, picked, "months", str(year))),
            button("Другой год", cal_action(revision, picked, "years")),
        ])
    keyboard.append([button("Начать заново", "сводка")])
    return text, keyboard
