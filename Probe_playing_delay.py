"""
Тестовый скрипт: замеряет РЕАЛЬНУЮ задержку между событием SMTC
(playback_info_changed -> Playing) и моментом, когда в аудио-сессии
Telegram реально появляется звук (peak > порога).

Нужен, чтобы откалибровать окно подтверждения (REAL_AUDIO_CONFIRM_RETRIES/
REAL_AUDIO_CONFIRM_INTERVAL) в основном скрипте - в частности, для видео,
где реакция сейчас, похоже, не успевает поймать звук.

Как пользоваться:
1. В окружении с Python 3.12: pip install pycaw comtypes winsdk
2. python probe_playing_delay.py
3. По очереди: голосовое, кружок, видео (несколько раз каждое, с паузами
   между тестами, чтобы легко было понять, где какой лог).
4. На каждое Playing-событие скрипт сам сэмплит peak каждые 50мс в течение
   5 секунд и печатает первый момент, когда звук реально появился, и через
   сколько мс после события это произошло.
5. Пришлите лог - по нему подберём точные цифры для основного скрипта.

Требования: pip install pycaw comtypes winsdk
"""

import asyncio
import datetime
import threading
import time

import comtypes
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
from winsdk.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager,
)

PROCESS_NAME = "Telegram.exe"
TELEGRAM_APP_ID = "Telegram.TelegramDesktop"
VOLUME_THRESHOLD = 0.02

SAMPLE_INTERVAL = 0.05   # как часто сэмплить peak после события, сек
SAMPLE_DURATION = 5.0    # сколько секунд сэмплить после каждого Playing

STATUS_NAMES = {0: "CLOSED", 1: "OPENED", 2: "CHANGING", 3: "STOPPED", 4: "PLAYING", 5: "PAUSED"}


def ts():
    return datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]


def log(msg):
    print(f"[{ts()}] {msg}")


def ensure_com():
    try:
        comtypes.CoInitialize()
    except OSError:
        pass


def get_telegram_peak():
    sessions = AudioUtilities.GetAllSessions()
    for session in sessions:
        if session.Process and session.Process.name().lower() == PROCESS_NAME.lower():
            try:
                meter = session._ctl.QueryInterface(IAudioMeterInformation)
                return meter.GetPeakValue()
            except Exception:
                return None
    return None


def sample_after_playing_event():
    """Вызывается в момент события Playing - сэмплит peak и печатает,
    когда реально появился звук."""
    ensure_com()
    event_time = time.time()
    log("  -> начинаю сэмплировать peak после Playing...")
    found_at = None
    samples = []
    deadline = event_time + SAMPLE_DURATION
    while time.time() < deadline:
        peak = get_telegram_peak()
        samples.append(peak)
        if peak is not None and peak > VOLUME_THRESHOLD and found_at is None:
            found_at = time.time()
            delay_ms = (found_at - event_time) * 1000
            log(f"  -> ЗВУК ПОЯВИЛСЯ через {delay_ms:.0f} мс после события (peak={peak:.4f})")
            break
        time.sleep(SAMPLE_INTERVAL)

    if found_at is None:
        log(f"  -> звук НЕ появился за {SAMPLE_DURATION} сек сэмплирования! "
            f"peak-и по ходу: {[round(p, 3) if p is not None else None for p in samples]}")


def on_playback_info_changed(session, args):
    ensure_com()
    try:
        info = session.get_playback_info()
        status = int(info.playback_status)
    except Exception as e:
        log(f"ошибка чтения playback_info: {e}")
        return

    log(f"EVENT playback_info_changed -> {STATUS_NAMES.get(status, status)}")

    if status == 4:  # Playing
        # сэмплируем в отдельном потоке, чтобы не блокировать обработку
        # дальнейших событий SMTC на время сэмплирования
        threading.Thread(target=sample_after_playing_event, daemon=True).start()


state = {"session": None, "token": None}


def rescan(manager):
    ensure_com()
    sessions = manager.get_sessions()
    found = None
    for s in sessions:
        try:
            if s.source_app_user_model_id == TELEGRAM_APP_ID:
                found = s
                break
        except Exception:
            continue

    old_session, old_token = state["session"], state["token"]
    if old_session is not None and old_token is not None:
        try:
            old_session.remove_playback_info_changed(old_token)
        except Exception:
            pass

    if found is None:
        state["session"] = None
        state["token"] = None
        if old_session is not None:
            log("SMTC-сессия Telegram полностью пропала")
        return

    token = found.add_playback_info_changed(on_playback_info_changed)
    state["session"] = found
    state["token"] = token
    status = int(found.get_playback_info().playback_status)
    log(f"текущая сессия Telegram найдена, статус: {STATUS_NAMES.get(status)}")

    if status == 4:  # уже Playing прямо на "холодном" обнаружении сессии -
                      # раньше это никак не замерялось, теперь тоже сэмплируем
        threading.Thread(target=sample_after_playing_event, daemon=True).start()


def on_sessions_changed(manager, args):
    rescan(manager)


async def main():
    ensure_com()
    manager = await MediaManager.request_async()
    manager.add_sessions_changed(on_sessions_changed)
    rescan(manager)

    log("Слежу за SMTC... По очереди: гс, кружок, видео (несколько раз, с паузами). Ctrl+C для остановки.\n")

    while True:
        await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nОстановлено.")