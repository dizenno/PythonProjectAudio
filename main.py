"""
Скрипт для Windows: ставит на паузу браузер (например, вкладку с Яндекс.Музыкой)
когда в Telegram Desktop начинает проигрываться голосовое/видеосообщение,
и возобновляет воспроизведение, когда оно точно закончилось.

Как определяем "началось/закончилось" (после экспериментов и диагностики):
- Используем Windows SMTC (System Media Transport Controls,
  Windows.Media.Control) - тот же API, через который система рисует
  плашку "сейчас играет" с кнопками play/pause.
- Telegram регистрирует SMTC-сессию при проигрывании гс/видео/кружочков,
  но НЕ регистрирует её на короткие звуки уведомлений - это и даёт честное
  разделение "медиа vs уведомление", в отличие от простого мониторинга
  громкости (там всё звучит одинаково).
- "Началось" = SMTC-сессия Telegram перешла в статус Playing - реагируем
  СРАЗУ, без проверки реальной громкости звука. Раньше здесь была доп.
  проверка через peak аудио-сессии Telegram (на случай "призрачной"
  сессии), но эксперименты показали, что задержка между событием Playing
  и реальным звуком у гс/видео/кружков не постоянна (может быть и 50мс,
  и больше секунды - зависит от того, как записано само сообщение), так
  что надёжного таймаута для такой проверки не существует в принципе.
  От самой проблемы "призрака" избавились по-другому: мы ищем сессию
  Telegram через полный список (manager.get_sessions() + фильтр по
  source_app_user_model_id), а не через понятие "текущая" сессия
  (get_current_session()) - именно в последнем и проявлялся баг
  Windows/Telegram с "воскресающей" сессией. В нашем подходе он на
  практике не воспроизвёлся ни разу за несколько прогонов диагностики.
- "Закончилось" определяем по статусам SMTC максимально точно (после
  экспериментов с реальными логами):
  - Closed - надёжный мгновенный сигнал настоящего конца (в тестах всегда
    совпадал с реальным исчезновением сессии из списка).
  - Stopped - бывает двух видов: мгновенный технический блип между двумя
    гс в очереди (единицы-десятки мс, сразу сменяется новым Playing) или
    настоящее закрытие видео крестиком (зависает надолго, Telegram иногда
    не убирает SMTC-сессию сразу). Различаем через короткое ожидание
    STOP_CONFIRM_DELAY - если за это время не пришёл новый Playing, значит
    это настоящий конец, а не блип.
  - Полное исчезновение сессии из общего списка - тоже сигнал конца,
    как дополнительная подстраховка (на случай, если статус Closed
    почему-то не прилетел).
  - Paused - НИКОГДА не считаем концом (это может быть и ручная пауза
    на секунду, и на 10 минут - надёжного способа отличить нет, поэтому
    просто ждём).

Что при этом происходит со звуком:
- На старте: глушим (mute) сам звук Telegram на PAUSE_SETTLE_DELAY секунд,
  параллельно отправляем медиа-клавишу Pause браузеру (если музыка реально
  играла - проверяем через аудио-сессию браузера), и поднимаем общую
  громкость системы на VOLUME_BOOST, чтобы гс было лучше слышно.
- На конце: возвращаем громкость на место сразу, а музыку возобновляем не
  мгновенно, а через MUSIC_RESUME_DELAY секунд (и только если музыка была
  на паузе именно из-за нас) - это гасит дребезг при быстром открытии
  следующего гс сразу после закрытия предыдущего.

Работает как иконка в трее (pystray), без консольного окна. Логи дублируются
в файл telegram_voice_pause.log рядом со скриптом/exe - удобно посмотреть,
что происходило, когда программа работает без консоли.

Требования:
    pip install pycaw comtypes pystray pillow winsdk
    (winsdk ставится из готового wheel только под Python 3.9-3.12,
    под 3.13 будет собираться из исходников и может не собраться -
    используйте окружение с Python 3.12)

Запуск для проверки (без сборки в exe):
    pythonw.exe telegram_voice_pause.py

Как собрать в один .exe без консоли:
    pip install pyinstaller
    pyinstaller --onefile --noconsole --name TelegramVoicePause telegram_voice_pause.py
Готовый файл появится в папке dist/TelegramVoicePause.exe
"""

import asyncio
import datetime
import os
import sys
import threading
import time

import comtypes
import pystray
from PIL import Image, ImageDraw
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation, ISimpleAudioVolume
from winsdk.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager,
)

import ctypes

# ---------------------- НАСТРОЙКИ ----------------------

PROCESS_NAME = "Telegram.exe"        # имя процесса Telegram Desktop (для pycaw)
TELEGRAM_APP_ID = "Telegram.TelegramDesktop"  # id приложения в SMTC

VOLUME_THRESHOLD = 0.02              # порог "тишина/звук" для проверки реального peak

VOLUME_BOOST = 0.30                  # на сколько прибавлять общую громкость системы
                                      # на время гс (0.0 - 1.0, подстройте под себя)

PAUSE_SETTLE_DELAY = 0.25            # сколько сек глушить Telegram и ждать после
                                      # команды паузы, прежде чем прибавлять громкость

MUSIC_RESUME_DELAY = 1.0             # сколько сек ждать после того, как SMTC-сессия
                                      # Telegram полностью пропала, прежде чем
                                      # возобновить музыку (защита от дребезга при
                                      # быстром открытии следующего гс)

BROWSER_PROCESS_NAME = "browser.exe" # процесс браузера, где открыта Яндекс.Музыка.
                                      # По умолчанию - Яндекс Браузер (browser.exe).
                                      # Если у вас другой браузер - поменяйте на:
                                      # "chrome.exe", "msedge.exe" (Edge),
                                      # "firefox.exe" (Firefox) и т.д.
                                      # Точное имя - диспетчер задач -> "Подробности"

STOP_CONFIRM_DELAY = 0.5             # сколько сек ждать после статуса Stopped, прежде
                                      # чем считать это реальным концом (а не мгновенным
                                      # техническим переключением между гс в очереди -
                                      # такое переключение занимает единицы-десятки мс,
                                      # так что 0.5 сек - безопасный запас)

SMTC_PLAYBACK_STATUS_CLOSED = 0      # значения enum
SMTC_PLAYBACK_STATUS_STOPPED = 3     # GlobalSystemMediaTransportControlsSessionPlaybackStatus
SMTC_PLAYBACK_STATUS_PLAYING = 4

# ---------------------- ЛОГИРОВАНИЕ В ФАЙЛ ----------------------
# Программа работает без консоли, поэтому print() никто не увидит -
# дублируем всё в файл рядом со скриптом/exe.

LOG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(sys.argv[0])), "telegram_voice_pause.log"
)


def log(msg):
    line = f"[{datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]}] {msg}"
    print(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def ensure_com():
    """COM нужно инициализировать в каждом потоке отдельно - вызывается
    защитно перед любым использованием pycaw, повторный вызов безопасен."""
    try:
        comtypes.CoInitialize()
    except OSError:
        pass


# ---------------------- МЕДИА-КЛАВИША ----------------------

VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002


def send_media_play_pause():
    ctypes.windll.user32.keybd_event(VK_MEDIA_PLAY_PAUSE, 0, 0, 0)
    ctypes.windll.user32.keybd_event(VK_MEDIA_PLAY_PAUSE, 0, KEYEVENTF_KEYUP, 0)


# ---------------------- ОБЩАЯ ГРОМКОСТЬ СИСТЕМЫ ----------------------

def get_volume_interface():
    speakers = AudioUtilities.GetSpeakers()
    return speakers.EndpointVolume


def get_master_volume(volume_interface):
    return volume_interface.GetMasterVolumeLevelScalar()


def set_master_volume(volume_interface, value):
    value = max(0.0, min(1.0, value))
    volume_interface.SetMasterVolumeLevelScalar(value, None)


# ---------------------- АУДИО-СЕССИЯ TELEGRAM (pycaw) ----------------------

def get_telegram_audio_session():
    sessions = AudioUtilities.GetAllSessions()
    for session in sessions:
        if session.Process and session.Process.name().lower() == PROCESS_NAME.lower():
            return session
    return None


def mute_telegram(session, mute):
    simple_volume = session._ctl.QueryInterface(ISimpleAudioVolume)
    simple_volume.SetMute(1 if mute else 0, None)


def browser_is_playing():
    sessions = AudioUtilities.GetAllSessions()
    for session in sessions:
        if session.Process and session.Process.name().lower() == BROWSER_PROCESS_NAME.lower():
            try:
                meter = session._ctl.QueryInterface(IAudioMeterInformation)
                if meter.GetPeakValue() > VOLUME_THRESHOLD:
                    return True
            except Exception:
                continue
    return False


# ---------------------- ОСНОВНОЙ КОНТРОЛЛЕР ----------------------

class Controller:
    def __init__(self):
        self.lock = threading.Lock()
        self.volume_interface = None
        self.is_playing = False          # мы сейчас в состоянии "гс идёт" (среагировали)
        self.music_paused_by_us = False  # музыка на паузе из-за нас, ещё не возобновлена
        self.original_volume = None
        self.pending_resume_timer = None
        self.telegram_smtc_session = None
        self.playback_token = None
        self.pending_stop_confirm_timer = None  # таймер короткого подтверждения Stopped

    # ---- реакция на старт ----

    def react_start(self):
        with self.lock:
            first_in_chain = not self.is_playing
            if first_in_chain:
                self.is_playing = True
                if self.pending_resume_timer is not None:
                    self.pending_resume_timer.cancel()
                    self.pending_resume_timer = None

            ensure_com()
            audio_session = get_telegram_audio_session()
            if audio_session:
                try:
                    mute_telegram(audio_session, True)
                except Exception as e:
                    log(f"не удалось замьютить Telegram: {e}")

            # эту проверку делаем ВСЕГДА, даже если мы уже внутри цепочки
            # (видео -> гс без исчезновения сессии) - иначе можно пропустить
            # музыку, которую включили между двумя медиа подряд
            if self.music_paused_by_us:
                log("медиа началось -> музыка и так уже на паузе (с прошлого раза)")
            else:
                if browser_is_playing():
                    log("медиа началось -> музыка играла -> пауза")
                    send_media_play_pause()
                    self.music_paused_by_us = True
                else:
                    log("медиа началось -> музыка и так не играла -> не трогаю")

            time.sleep(PAUSE_SETTLE_DELAY)

            if audio_session:
                try:
                    mute_telegram(audio_session, False)
                except Exception as e:
                    log(f"не удалось размьютить Telegram: {e}")

            # громкость поднимаем ТОЛЬКО один раз за всю цепочку - иначе
            # при видео -> гс -> ещё гс громкость наслаивалась бы каждый раз
            if first_in_chain and self.volume_interface is not None:
                original = get_master_volume(self.volume_interface)
                self.original_volume = original
                set_master_volume(self.volume_interface, original + VOLUME_BOOST)
                log(f"громкость {original:.2f} -> {original + VOLUME_BOOST:.2f}")

    # ---- реакция на "точно закончилось" ----

    def schedule_resume(self):
        with self.lock:
            if not self.is_playing:
                return
            self.is_playing = False

            if self.volume_interface is not None and self.original_volume is not None:
                set_master_volume(self.volume_interface, self.original_volume)
                log(f"сессия Telegram пропала -> громкость обратно {self.original_volume:.2f}")

            if self.music_paused_by_us:
                if self.pending_resume_timer is not None:
                    self.pending_resume_timer.cancel()
                timer = threading.Timer(MUSIC_RESUME_DELAY, self.do_resume)
                timer.daemon = True
                self.pending_resume_timer = timer
                timer.start()

    def do_resume(self):
        ensure_com()
        with self.lock:
            if not self.music_paused_by_us:
                return
            log("возобновляю музыку")
            send_media_play_pause()
            self.music_paused_by_us = False
            self.pending_resume_timer = None

    # ---- обработка событий SMTC ----

    def on_playback_info_changed(self, session, args):
        ensure_com()
        try:
            info = session.get_playback_info()
            status = int(info.playback_status)
        except Exception as e:
            log(f"ошибка чтения playback_info: {e}")
            return

        if status == SMTC_PLAYBACK_STATUS_PLAYING:
            # новое воспроизведение - отменяем любое незавершённое
            # подтверждение Stopped, раз оно оказалось лишь блиппом
            # между двумя гс в очереди, а не настоящим концом
            self.cancel_stop_confirm()
            self.react_start()

        elif status == SMTC_PLAYBACK_STATUS_STOPPED:
            # Stopped бывает двух видов: мгновенный технический блип между
            # гс в очереди (доли секунды, сразу сменяется новым Playing) или
            # настоящее закрытие видео крестиком (зависает надолго). Ждём
            # STOP_CONFIRM_DELAY - если за это время не пришёл новый Playing,
            # считаем это настоящим концом
            self.schedule_stop_confirm()

        elif status == SMTC_PLAYBACK_STATUS_CLOSED:
            # Closed - надёжный, мгновенный сигнал настоящего конца
            # (в тестах всегда совпадал с реальным исчезновением сессии)
            self.cancel_stop_confirm()
            log("статус Closed -> считаю концом сразу")
            self.schedule_resume()

        # Paused - ничего не делаем, это может быть и ручная долгая пауза,
        # надёжного способа отличить "ненадолго" от "надолго" тут нет

    def rescan_telegram_session(self, manager):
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

        with self.lock:
            old_session = self.telegram_smtc_session
            old_token = self.playback_token

        if old_session is not None and old_token is not None:
            try:
                old_session.remove_playback_info_changed(old_token)
            except Exception:
                pass

        if found is None:
            with self.lock:
                self.telegram_smtc_session = None
                self.playback_token = None
            if old_session is not None:
                log("SMTC-сессия Telegram полностью пропала")
            self.cancel_stop_confirm()
            self.schedule_resume()
            return

        token = found.add_playback_info_changed(self.on_playback_info_changed)
        with self.lock:
            self.telegram_smtc_session = found
            self.playback_token = token

        # сразу проверяем текущий статус - вдруг уже Playing
        self.on_playback_info_changed(found, None)

    def on_sessions_changed(self, manager, args):
        self.rescan_telegram_session(manager)

    def schedule_stop_confirm(self):
        with self.lock:
            if self.pending_stop_confirm_timer is not None:
                self.pending_stop_confirm_timer.cancel()
            timer = threading.Timer(STOP_CONFIRM_DELAY, self.confirm_stop)
            timer.daemon = True
            self.pending_stop_confirm_timer = timer
            timer.start()

    def confirm_stop(self):
        with self.lock:
            self.pending_stop_confirm_timer = None
        log(f"Stopped держится дольше {STOP_CONFIRM_DELAY:.1f} сек без нового "
            f"Playing -> считаю настоящим концом (не блип в очереди)")
        self.schedule_resume()

    def cancel_stop_confirm(self):
        with self.lock:
            if self.pending_stop_confirm_timer is not None:
                self.pending_stop_confirm_timer.cancel()
                self.pending_stop_confirm_timer = None

    def cancel_pending(self):
        with self.lock:
            if self.pending_resume_timer is not None:
                self.pending_resume_timer.cancel()
                self.pending_resume_timer = None
        self.cancel_stop_confirm()


# ---------------------- АСИНХРОННЫЙ ЦИКЛ (SMTC) ----------------------

async def async_main(controller, stop_event):
    ensure_com()
    controller.volume_interface = get_volume_interface()

    manager = await MediaManager.request_async()
    manager.add_sessions_changed(controller.on_sessions_changed)
    controller.rescan_telegram_session(manager)

    log("Слежу за SMTC-сессиями Telegram... (остановка через трей)")

    while not stop_event.is_set():
        await asyncio.sleep(0.3)

    log("Мониторинг остановлен.")


def run_monitor_thread(controller, stop_event):
    comtypes.CoInitialize()
    try:
        asyncio.run(async_main(controller, stop_event))
    finally:
        comtypes.CoUninitialize()


# ---------------------- ТРЕЙ ----------------------

def create_icon_image():
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((4, 4, 60, 60), fill=(0, 150, 255, 255))
    draw.ellipse((22, 18, 42, 38), fill=(255, 255, 255, 255))
    draw.rectangle((38, 12, 42, 30), fill=(255, 255, 255, 255))
    return image


def run_tray():
    controller = Controller()
    stop_event = threading.Event()

    thread = threading.Thread(
        target=run_monitor_thread, args=(controller, stop_event), daemon=True
    )
    thread.start()

    def on_quit(icon, item):
        stop_event.set()
        controller.cancel_pending()
        icon.stop()

    icon = pystray.Icon(
        "telegram_voice_pause",
        create_icon_image(),
        "Telegram Voice Pause",
        menu=pystray.Menu(
            pystray.MenuItem("Работает...", None, enabled=False),
            pystray.MenuItem("Выход", on_quit),
        ),
    )
    icon.run()


if __name__ == "__main__":
    run_tray()