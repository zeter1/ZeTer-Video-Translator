from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

from videotranslator.core.instance_lock import ApplicationInstanceAlreadyRunning, ApplicationInstanceLock
from videotranslator.core.storage_startup import find_startup_transaction_blockers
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


def _block_unresolved_migration():
    """Never load the queue while an unaccepted transaction is present."""
    blockers = find_startup_transaction_blockers()
    if not blockers:
        return False
    notice_root = None
    try:
        notice_root = tk.Tk()
        notice_root.withdraw()
        locations = "\n".join(f"{item.path or 'Не удалось определить путь'} ({item.reason})"
                              for item in blockers[:5])
        if len(blockers) > 5:
            locations += f"\nДругих проблемных путей: {len(blockers) - 5}"
        messagebox.showerror(
            "Требуется восстановление хранилища",
            "Безопасный запуск заблокирован: состояние миграции не подтверждено.\n\n"
            f"{locations}\n\n"
            "Не удаляйте журнал, папки миграции и старые данные. "
            "Для продолжения необходима проверка восстановления. "
            "Очередь переводов не открыта.",
            parent=notice_root,
        )
    except Exception:
        # A failed dialog must not authorize loading partially published data.
        pass
    finally:
        try:
            if notice_root is not None:
                notice_root.destroy()
        except Exception:
            pass
    return True


def main():
    # The legacy instance-lock constructor may create a checkpoint scaffold.
    # Check before it and repeat after acquiring the lock, before App.
    if _block_unresolved_migration():
        return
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
        if _block_unresolved_migration():
            return
        root = tk.Tk()
        app = App(root)
        # Observed lock location at startup, not authorization to switch roots.
        app._storage_queue_lock_path = getattr(instance_lock, "path", None)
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
