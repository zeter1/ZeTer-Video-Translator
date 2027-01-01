from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

from videotranslator.core.instance_lock import ApplicationInstanceAlreadyRunning, ApplicationInstanceLock
from videotranslator.core.storage_startup import (
    find_startup_transaction_blockers, select_startup_queue, verify_startup_queue, QueueConflict)
from videotranslator.core.paths import pin_legacy_queue, release_legacy_queue, active_storage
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


def _show_queue_selection_error(exc):
    notice_root = None
    try:
        notice_root = tk.Tk()
        notice_root.withdraw()
        messagebox.showerror(
            "Требуется выбор очереди переводов",
            "Безопасный запуск очереди заблокирован.\n\n"
            f"{exc}\n\nНе удаляйте старые данные. Переводы не открыты и не перенесены.",
            parent=notice_root)
    except Exception:
        pass
    finally:
        try:
            if notice_root is not None:
                notice_root.destroy()
        except Exception:
            pass


def main():
    # Check migration artifacts before any queue scaffold, then select the
    # actual retained legacy queue and acquire its exact compatible OS lock.
    if _block_unresolved_migration():
        return
    startup_logger = None
    startup_problem_logger = None
    app = None
    root = None
    queue_binding = None
    library_env = {}
    request = None
    try:
        try:
            selection = select_startup_queue()
        except QueueConflict as conflict:
            notice = tk.Tk()
            notice.withdraw()
            try:
                first, second = conflict.roots
                choice = messagebox.askyesnocancel("Выбор очереди",
                    "Найдены две очереди. Выберите одну для этого запуска. Обе останутся на месте.\n\n"
                    f"Да — {first}\nНет — {second}\nОтмена — выйти.\n\n"
                    "Для постоянного выбора задайте VIDEO_TRANSLATOR_RUNTIME_DIR.", parent=notice)
            finally:
                notice.destroy()
            if choice is None:
                return
            selection = select_startup_queue(manual=first if choice else second)
        instance_lock = ApplicationInstanceLock(selection.lock_path)
    except (OSError, RuntimeError, ValueError) as exc:
        _show_queue_selection_error(exc)
        return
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
    except (OSError, RuntimeError, ValueError) as exc:
        _show_queue_selection_error(exc)
        return
    try:
        if _block_unresolved_migration():
            return
        try:
            verify_startup_queue(selection, instance_lock)
            queue_binding = pin_legacy_queue(selection.translated)
        except (OSError, RuntimeError, ValueError) as exc:
            _show_queue_selection_error(exc)
            return
        from videotranslator.core.paths import configure_library_storage
        library_env = configure_library_storage(active_storage())
        root = tk.Tk()
        app = App(root)
        storage = active_storage()
        app._storage_queue_lock_path = instance_lock.path
        app._storage_queue_selection_reason = selection.reason
        app._problem("storage_selected", storage_mode=storage.selection.mode, reason=selection.reason,
                     retained=storage.retained, queue_loaded=True,
                     imported_snapshot=any((selection.root / "backups").glob("verified-.vt-transaction-*")),
                     task_count=len(app._task_queue_state.get("tasks", [])) if isinstance(app._task_queue_state, dict) else 0)
        if storage.selection.mode == "fallback" or temporary_executable():
            from videotranslator.ui.storage_info import startup_notice
            app._safe_after(100, startup_notice, app, temporary_executable())
        root.mainloop()
        if getattr(app, "_closing", False):
            request = vars(app).get("_storage_import_request")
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
            if not request and root is not None and root.winfo_exists():
                root.destroy()
        except Exception:
            pass
        _release_after_worker_exit(app, instance_lock)
        # If joining a live worker failed, keep the binding as well as the lock.
        if queue_binding is not None:
            release_legacy_queue(queue_binding)
        if library_env:
            import os
            for key, value in library_env.items():
                if os.environ.get(key) == value:
                    os.environ.pop(key)

    if request:
        from videotranslator.ui.storage_info import import_after_close
        try:
            import_after_close(app, request)
        finally:
            try:
                if app.problem_logger:
                    app.problem_logger.close()
            finally:
                root.destroy()


def temporary_executable():
    import sys
    import tempfile
    from pathlib import Path
    if not getattr(sys, "frozen", False):
        return False
    return Path(sys.executable).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
