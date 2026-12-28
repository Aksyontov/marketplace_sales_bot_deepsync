import json
import os
from http.client import HTTPException
from pathlib import Path
from shutil import copyfileobj
from typing import BinaryIO
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from https_context import https_context


MAX_MESSAGE_LENGTH = 4096
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024


class TelegramError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class Telegram:
    def __init__(self, token: str):
        self.token = token

    @classmethod
    def from_env(cls):
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not token:
            env_file = Path(__file__).with_name(".env")
            try:
                lines = env_file.read_text(encoding="utf-8-sig").splitlines()
            except FileNotFoundError:
                lines = []
            except (OSError, UnicodeError):
                raise ValueError("Не удалось прочитать файл .env рядом с bot.py.") from None

            for line in lines:
                name, separator, value = line.partition("=")
                if separator and name.strip() == "TELEGRAM_BOT_TOKEN":
                    token = value.strip().strip("'\"")
                    break
        if not token:
            raise ValueError("Укажите токен в строке TELEGRAM_BOT_TOKEN= в файле .env рядом с bot.py.")
        return cls(token)

    def call(self, method: str, params: dict, *, timeout: int = 10):
        request = Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(params).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=timeout, context=https_context()) as response:
                body = json.load(response)
        except HTTPError as error:
            raise TelegramError(f"Код ответа Telegram: {error.code}.", error.code) from None
        except (URLError, OSError, ValueError):
            raise TelegramError("Не удалось получить ответ от Telegram.") from None
        if not isinstance(body, dict) or body.get("ok") is not True:
            raise TelegramError("Telegram отклонил запрос.")
        return body["result"]

    def send(self, chat_id: int, message: str, **params) -> dict:
        if len(message) > MAX_MESSAGE_LENGTH:
            raise ValueError(f"Сообщение превышает ограничение Telegram в {MAX_MESSAGE_LENGTH} символов.")
        return self.call("sendMessage", {"chat_id": chat_id, "text": message, **params})

    def download(self, file_id: str, destination: BinaryIO) -> None:
        file = self.call("getFile", {"file_id": file_id})
        if not file.get("file_path"):
            raise TelegramError("Telegram не вернул путь к файлу.")
        path = quote(file["file_path"])
        url = f"https://api.telegram.org/file/bot{self.token}/{path}"
        try:
            start = destination.tell()
            with urlopen(url, timeout=10, context=https_context()) as response:
                copyfileobj(response, destination, length=64 * 1024)
        except (URLError, OSError, HTTPException):
            raise TelegramError("Не удалось скачать файл из Telegram.") from None
        size = file.get("file_size")
        if size is not None and destination.tell() - start != size:
            raise TelegramError("Файл загрузился не полностью.")
