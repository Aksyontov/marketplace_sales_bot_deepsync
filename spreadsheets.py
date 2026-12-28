import csv
import re
from collections.abc import Iterable
from datetime import date, datetime
from io import TextIOWrapper
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, build_opener
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from analysis import NUMBERS
from https_context import https_context


SHEETS_PREFIX = "https://docs.google.com/spreadsheets/"
SHEETS_ACCESS = (
    "Google Таблица не открывается. В Google Таблицах нажмите «Поделиться», "
    "выберите «Все, у кого есть ссылка» и «Читатель», затем отправьте ссылку снова."
)
DATE_COLUMNS = {"Дата", "Дата ближайшей поставки"}
NUMBER_COLUMNS = set(NUMBERS.values())


def cell_text(value: object, heading: str) -> str:
    if value is None:
        return ""
    if heading in DATE_COLUMNS:
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, str) and re.fullmatch(r"\s*\d{1,2}\.\d{1,2}\.\d{4}\s*", value):
            try:
                return datetime.strptime(value.strip(), "%d.%m.%Y").date().isoformat()
            except ValueError:
                return value.strip()
    if heading in NUMBER_COLUMNS:
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        if isinstance(value, str):
            cleaned = re.sub(r"[ \u00a0\u202f]+", "", value.strip()).removesuffix("₽")
            if re.fullmatch(r"[+-]?\d+(?:[.,]0+)?", cleaned):
                return re.split(r"[.,]", cleaned)[0]
    return str(value).strip()


def write_rows(rows: Iterable[Iterable[object]], target: Path) -> None:
    with target.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        headings: list[str] | None = None
        for row in rows:
            values = list(row)
            while values and values[-1] in (None, ""):
                values.pop()
            if not values:
                continue
            if headings is None:
                headings = [cell_text(value, "") for value in values]
                writer.writerow(headings)
            else:
                writer.writerow(
                    cell_text(value, headings[index] if index < len(headings) else "")
                    for index, value in enumerate(values)
                )


def excel_to_csv(source: Path, target: Path) -> None:
    if source.suffix == ".xlsx":
        try:
            from openpyxl import load_workbook
            from openpyxl.utils.exceptions import InvalidFileException
        except ModuleNotFoundError:
            raise ValueError("Для чтения Excel установите пакеты из requirements.txt.") from None
        try:
            workbook = load_workbook(source, read_only=True, data_only=True, keep_links=False)
            try:
                if not workbook.worksheets:
                    raise ValueError("В Excel-файле нет листов.")
                sheet = workbook.worksheets[0]
                sheet.reset_dimensions()
                write_rows(sheet.iter_rows(values_only=True), target)
            finally:
                workbook.close()
        except (InvalidFileException, BadZipFile, ParseError, KeyError, TypeError, ValueError):
            raise ValueError("Не удалось прочитать Excel. Откройте файл и сохраните его заново "
                             "в формате .xlsx.") from None
    else:
        try:
            import xlrd
        except ModuleNotFoundError:
            raise ValueError("Для чтения Excel установите пакеты из requirements.txt.") from None
        try:
            workbook = xlrd.open_workbook(source, on_demand=True)
            try:
                sheet = workbook.sheet_by_index(0)
                write_rows((
                    [xlrd.xldate_as_datetime(cell.value, workbook.datemode)
                     if cell.ctype == xlrd.XL_CELL_DATE else cell.value for cell in row]
                    for row in sheet.get_rows()
                ), target)
            finally:
                workbook.release_resources()
        except (xlrd.XLRDError, xlrd.xldate.XLDateError, IndexError, UnicodeError, ValueError):
            raise ValueError("Не удалось прочитать Excel. Откройте файл и сохраните его заново "
                             "в формате .xlsx.") from None


def sheets_export_url(link: str) -> str:
    url = urlsplit(link.strip())
    if url.scheme != "https" or url.netloc != "docs.google.com":
        raise ValueError("Пришлите ссылку на таблицу из Google Таблиц.")
    path = re.fullmatch(r"/spreadsheets/d/([A-Za-z0-9_-]+)(?:/(?:edit|view|preview))?/?", url.path)
    if not path:
        raise ValueError("Пришлите ссылку, которую Google Таблицы выдают через «Поделиться».")
    query = parse_qs(url.query)
    fragment = parse_qs(url.fragment)
    options = {"format": "csv"}
    gid = fragment.get("gid", query.get("gid", [""]))[0]
    if gid:
        if not re.fullmatch(r"\d{1,12}", gid, flags=re.ASCII):
            raise ValueError("В ссылке указан неизвестный лист Google Таблиц.")
        options["gid"] = gid
    resource_key = query.get("resourcekey", [""])[0]
    if resource_key:
        options["resourcekey"] = resource_key
    return f"{SHEETS_PREFIX}d/{path[1]}/export?{urlencode(options)}"


class GoogleRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        target = urlsplit(new_url)
        host = target.hostname or ""
        if target.scheme != "https" or not (
            host == "docs.google.com" or host.endswith(".googleusercontent.com")
        ):
            raise ValueError(SHEETS_ACCESS)
        return super().redirect_request(request, response, code, message, headers, new_url)


def sheets_to_csv(link: str, destination: Path) -> None:
    url = sheets_export_url(link)
    opener = build_opener(GoogleRedirects(), HTTPSHandler(context=https_context()))
    try:
        with opener.open(url, timeout=20) as response:
            if response.headers.get_content_type() == "text/html":
                raise ValueError(SHEETS_ACCESS)
            with TextIOWrapper(response, encoding="utf-8-sig", newline="") as text:
                write_rows(csv.reader(text), destination)
    except HTTPError as error:
        if error.code in {401, 403, 404}:
            raise ValueError(SHEETS_ACCESS) from None
        raise ValueError("Google Таблицы не отдали файл. Проверьте ссылку и попробуйте ещё раз.") from None
    except (URLError, TimeoutError):
        raise ValueError("Не удалось загрузить таблицу из Google. Попробуйте ещё раз.") from None
