"""
Тестовый скрипт: проверяем СОБЫТИЙНУЮ модель SMTC (Windows.Media.Control)
вместо опроса (polling), который использовался в probe_smtc.py.

Что делает:
- Подписывается на manager.current_session_changed - срабатывает, когда
  Windows решает, что "текущая" медиа-сессия сменилась (например, Telegram
  начал что-то проигрывать, и стал текущей).
- Подписывается на session.playback_info_changed у текущей сессии -
  срабатывает при смене статуса (Playing/Paused/Stopped/...).
- Параллельно раз в 2 секунды выводит "контрольный" опрос текущего
  состояния напрямую (для сверки - не пропускают ли события что-то).

Как пользоваться:
1. pip install winsdk  (в окружении с Python 3.12, см. предыдущее сообщение)
2. python probe_smtc_events.py
3. Устройте: несколько гс подряд с разными паузами между ними, видео,
   видеосообщение, ручную паузу видео кнопкой в Telegram.
4. Смотрите на лог - засекайте:
   - действительно ли события приходят на каждое начало/конец
   - насколько быстро (сравнивайте метку времени события с моментом,
     когда вы реально нажали play)
   - не путается ли порядок при быстрых кликах подряд
   - что происходит в логе, когда вы жмёте паузу вручную на видео

Если во время работы вылезет AttributeError на строке с add_..._changed -
пришлите мне текст ошибки, значит в этой версии winsdk метод называется
чуть иначе, поправим.

Требования: pip install winsdk
"""

import asyncio
import time

from winsdk.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager,
)

TARGET_APP_ID = "Telegram.TelegramDesktop"

STATUS_NAMES = {
    0: "CLOSED",
    1: "OPENED",
    2: "CHANGING",
    3: "STOPPED",
    4: "PLAYING",
    5: "PAUSED",
}

# держим ссылки на текущую сессию и токены подписки, чтобы их не собрал GC
# (WinRT-подписки могут "отваливаться" молча, если объект-подписчик удалён)
state = {
    "current_session": None,
    "playback_token": None,
}


def ts():
    t = time.time()
    return time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}"


def log(msg):
    print(f"[{ts()}] {msg}")


def status_name(status):
    return STATUS_NAMES.get(int(status), f"UNKNOWN({status})")


def on_playback_info_changed(session, args):
    try:
        info = session.get_playback_info()
        app_id = session.source_app_user_model_id
        log(f"EVENT playback_info_changed  app_id={app_id!r}  status={status_name(info.playback_status)}")
    except Exception as e:
        log(f"EVENT playback_info_changed  (ошибка чтения: {e})")


def subscribe_to_session(session):
    # отписываемся от предыдущей сессии, если была
    prev = state["current_session"]
    if prev is not None and state["playback_token"] is not None:
        try:
            prev.remove_playback_info_changed(state["playback_token"])
        except Exception:
            pass

    state["current_session"] = session
    state["playback_token"] = None

    if session is None:
        log("current_session_changed -> сейчас нет текущей сессии (None)")
        return

    app_id = session.source_app_user_model_id
    info = session.get_playback_info()
    log(f"current_session_changed -> app_id={app_id!r}  status={status_name(info.playback_status)}")

    state["playback_token"] = session.add_playback_info_changed(on_playback_info_changed)


def on_current_session_changed(manager, args):
    log("EVENT current_session_changed")
    subscribe_to_session(manager.get_current_session())


async def heartbeat(manager):
    """Раз в 2 сек печатает 'контрольное' состояние - для сверки с событиями."""
    while True:
        await asyncio.sleep(2)
        session = manager.get_current_session()
        if session is None:
            log("heartbeat: текущей сессии нет")
            continue
        app_id = session.source_app_user_model_id
        info = session.get_playback_info()
        marker = " <-- Telegram" if app_id == TARGET_APP_ID else ""
        log(f"heartbeat: app_id={app_id!r} status={status_name(info.playback_status)}{marker}")


async def main():
    manager = await MediaManager.request_async()
    manager.add_current_session_changed(on_current_session_changed)
    subscribe_to_session(manager.get_current_session())

    log("Слежу за событиями SMTC (Ctrl+C для остановки).")
    log("Устройте гс подряд, видео, видеосообщение, ручную паузу видео - сверяйте события и heartbeat.\n")

    await heartbeat(manager)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nОстановлено.")