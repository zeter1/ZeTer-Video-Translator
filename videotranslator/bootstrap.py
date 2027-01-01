from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

from videotranslator.core.instance_lock import ApplicationInstanceAlreadyRunning, ApplicationInstanceLock
from videotranslator.diagnostics.file_logger import FileLogger
from videotranslator.diagnostics.problem_logger import ProblemLogger
from videotranslator.ui.app import App


def _release_after_worker_exit(app, instance_lock):
    """Do not hand the durable queue to another process while its worker lives.

    A GUI exception or unavailable Tk shutdown poll may end mainloop first.
    In that case keep the OS lock until the known worker exits; cancellation is
    cooperative, not proof of completion. This is not a universal model/cache
    writer exclusion contract.
    """
    thread = getattr(app, "_worker_thread", None)
    if thread is not None and thread.is_alive():
        event = getattr(app, "_cancel_event", None)
        if event is not None:
            event.set()
        # A daemon thread is not evidence that it has stopped writing.
        # Fail closed even if an uninterruptible third-party call delays exit.
        thread.join()
    instance_lock.release()


def main():
    startup_logger = None
    startup_problem_logger = None
    app = None
    root = None
    instance_lock = ApplicationInstanceLock()
    try:
        instance_lock.acquire()
    except ApplicationInstanceAlreadyRunning:
        notice_root = None
        try:
            notice_root = tk.Tk()
            notice_root.withdraw()
            messagebox.showwarning(
                "ZeTer Video Translator уже запущен",
                "Другая копия программы уже работает с этой очередью переводов.\n\n"
                "Используйте вкладку «Задачи» в уже запущенном окне — туда можно добавлять "
                "сколько угодно переводов, они выполнятся по порядку.",
                parent=notice_root,
            )
        except Exception:
            # A second instance must still exit cleanly on a headless/broken Tk
            # environment; inability to show the informational dialog does not
            # grant it ownership of the shared durable queue.
            pass
        finally:
            try:
                if notice_root is not None:
                    notice_root.destroy()
            except Exception:
                pass
        return
    try:
        root = tk.Tk()
        app = App(root)
        root.mainloop()
    except Exception as exc:
        try:
            startup_logger = FileLogger(prefix="video_translator_startup_error")
            startup_logger.write_exception("Критическая ошибка запуска программы", exc)
            startup_problem_logger = getattr(app, "problem_logger", None) if app is not None else None
            if startup_problem_logger is None:
                startup_problem_logger = ProblemLogger()
            startup_problem_logger.write_exception(
                "application_crashed",
                exc,
                message="Необработанная ошибка главного GUI-потока.",
            )
            messagebox.showerror(
                "Ошибка запуска",
                "Программа упала при запуске. Логи сохранены:\n"
                f"{startup_logger.path}\n"
                f"{startup_problem_logger.path}",
            )
        except Exception:
            pass
        raise
    finally:
        try:
            if startup_logger:
                startup_logger.close()
        except Exception:
            pass
        try:
            if startup_problem_logger:
                startup_problem_logger.close()
        except Exception:
            pass
        try:
            if root is not None and root.winfo_exists():
                root.destroy()
        except Exception:
            pass
        _release_after_worker_exit(app, instance_lock)
