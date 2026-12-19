"""Ошибки загрузчика. У каждой есть понятное пользователю сообщение на русском."""

from __future__ import annotations


class DownloadError(Exception):
    """Базовая ошибка. `user_message` показывается в интерфейсе, `retryable` — можно ли повторить."""

    user_message = "Не удалось скачать файл."
    retryable = False

    def __init__(self, detail: str = "", *, user_message: str | None = None) -> None:
        super().__init__(detail or self.user_message)
        self.detail = detail
        if user_message:
            self.user_message = user_message


class InvalidLink(DownloadError):
    user_message = "Ссылка некорректна или этот сервис пока не поддерживается."


class NotFound(DownloadError):
    user_message = "Файл или папка не найдены: возможно, их удалили или ссылка устарела."


class AccessDenied(DownloadError):
    user_message = "Владелец ограничил доступ к этому файлу или папке."


class AuthRequired(DownloadError):
    user_message = (
        "Этот файл нельзя скачать анонимно: сервис требует вход в аккаунт. "
        "Попросите владельца открыть доступ «всем, у кого есть ссылка»."
    )


class PasswordRequired(DownloadError):
    user_message = "Ссылка защищена паролем. Введите пароль в настройках ссылки."


class QuotaExceeded(DownloadError):
    user_message = "Исчерпан лимит скачивания у облачного сервиса. Загрузка продолжится позже."
    retryable = True


class LinkExpired(DownloadError):
    user_message = "Временная ссылка истекла — получаю новую."
    retryable = True


class RateLimited(DownloadError):
    user_message = "Сервер просит снизить частоту запросов — немного подождём."
    retryable = True

    def __init__(self, detail: str = "", retry_after: float | None = None) -> None:
        super().__init__(detail)
        self.retry_after = retry_after


class TransientNetworkError(DownloadError):
    user_message = "Связь с сервером прервалась — пробую восстановить загрузку."
    retryable = True


class NoInternet(DownloadError):
    user_message = "Нет подключения к интернету. Загрузка продолжится, когда связь появится."
    retryable = True


class DiskFull(DownloadError):
    user_message = "Недостаточно места на диске."


class NoWritePermission(DownloadError):
    user_message = "Нет прав на запись в выбранную папку. Выберите другую папку."


class FileExistsConflict(DownloadError):
    user_message = "Файл с таким именем уже существует."


class RemoteChanged(DownloadError):
    user_message = "Файл в облаке изменился во время загрузки — начинаю скачивание заново."
    retryable = True


class IntegrityError(DownloadError):
    user_message = "Проверка целостности не пройдена: файл скачан с ошибками."
    retryable = True


class ProviderFormatChanged(DownloadError):
    user_message = (
        "Сервис изменил формат страницы или ответа, и загрузчик не смог его разобрать. "
        "Нужно обновление приложения."
    )


class ListingFailed(DownloadError):
    user_message = "Не удалось получить список файлов в папке."
    retryable = True


class RangeNotSupported(DownloadError):
    user_message = "Сервер не поддерживает многопоточную загрузку — качаю в один поток."


class Cancelled(DownloadError):
    user_message = "Загрузка отменена."


class Paused(DownloadError):
    user_message = "Загрузка на паузе."


def user_text(exc: BaseException) -> str:
    """Безопасный текст для интерфейса: никогда не показываем traceback."""
    if isinstance(exc, DownloadError):
        return exc.user_message
    if isinstance(exc, PermissionError):
        return NoWritePermission.user_message
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return DiskFull.user_message
    return "Произошла непредвиденная ошибка. Подробности — в техническом журнале."
