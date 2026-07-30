"""
Диагностика №1: сколько у Telegram аудио-сессий на уровне Windows, и есть ли
у них различимые идентификаторы (Identifier / InstanceIdentifier).

Как пользоваться:
1. Запустите: python probe_sessions.py
2. Раз в 0.3 сек скрипт проверяет все аудио-сессии процесса Telegram.exe.
3. Когда видит звук - печатает список найденных сессий с их деталями.
4. Спровоцируйте уведомление (попросите кого-то написать вам) - посмотрите
   вывод.
5. Затем прослушайте голосовое - снова посмотрите вывод.
6. Сравните Identifier / InstanceIdentifier / IsSystemSoundsSession для
   обоих случаев:
   - если они РАЗНЫЕ (или сессий вообще несколько, и активна каждый раз
     другая) - отлично, звук можно различать программно.
   - если всё одинаковое - этот путь не сработает, идём дальше (SMTC).

Требования: pip install pycaw comtypes
"""

import time
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

PROCESS_NAME = "Telegram.exe"
VOLUME_THRESHOLD = 0.02
POLL_INTERVAL = 0.3


def dump_sessions():
    sessions = AudioUtilities.GetAllSessions()
    for session in sessions:
        if not session.Process:
            continue
        if session.Process.name().lower() != PROCESS_NAME.lower():
            continue

        try:
            meter = session._ctl.QueryInterface(IAudioMeterInformation)
            peak = meter.GetPeakValue()
        except Exception as e:
            peak = None
            print(f"  (не удалось получить peak: {e})")

        if peak is None or peak <= VOLUME_THRESHOLD:
            continue

        print("----- Активная сессия Telegram -----")
        print(f"  PID:                   {session.ProcessId}")
        print(f"  Peak (громкость):      {peak:.3f}")
        try:
            print(f"  DisplayName:           {session.DisplayName!r}")
        except Exception as e:
            print(f"  DisplayName:           <ошибка: {e}>")
        try:
            print(f"  Identifier:            {session.Identifier!r}")
        except Exception as e:
            print(f"  Identifier:            <ошибка: {e}>")
        try:
            print(f"  InstanceIdentifier:    {session.InstanceIdentifier!r}")
        except Exception as e:
            print(f"  InstanceIdentifier:    <ошибка: {e}>")
        try:
            print(f"  IsSystemSoundsSession: {session._ctl.IsSystemSoundsSession()}")
        except Exception as e:
            print(f"  IsSystemSoundsSession: <ошибка: {e}>")
        print()


def main():
    print(f"Слежу за аудио-сессиями {PROCESS_NAME}... (Ctrl+C для остановки)")
    print("Сначала спровоцируйте уведомление, посмотрите вывод.")
    print("Потом прослушайте голосовое, посмотрите вывод. Сравните.\n")
    while True:
        dump_sessions()
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено.")