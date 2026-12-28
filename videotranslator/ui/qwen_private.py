"""Owner-side Qwen vertical route for a trusted private acceptance contour.

Normal app startup never attaches this adapter. Only an explicit trusted in-process
service may attach it before UI construction. No config, JS payload, environment
variable or queue record can enable it or supply runtime/source pins. Native UI
collects explicit consent and reference inputs; only identity snapshots persist.
"""
import os
from pathlib import Path
import tempfile
import threading
import wave
from uuid import uuid4

from videotranslator.recovery.batch import create_batch_recovery_state, private_qwen_selection
from videotranslator.tts.local_contract import LocalTTSError
from videotranslator.tts.qwen_bridge import PrivateQwenBridge, PrivateQwenQueueController


def private_adapter(owner):
    adapter = getattr(owner, '_private_qwen_ui', None)
    if (type(adapter) is PrivateQwenUIAdapter and adapter.service.manager is getattr(owner, 'runtime_model_manager', None)
            and getattr(owner, '_private_qwen_queue', adapter.controller) is adapter.controller):
        return adapter
    return None


def attach_private_startup(owner, service):
    """Bind only a trusted in-process service to a dedicated acceptance profile.

    The runtime-directory environment variable selects state storage, not access.
    Normal startup passes no service. This is not a native security sandbox.
    """
    from videotranslator.models.manager_v8 import RuntimeModelManager
    if type(service) is not PrivateQwenBridge or type(service.manager) is not RuntimeModelManager:
        raise TypeError('Expected trusted PrivateQwenBridge and RuntimeModelManager')
    configured = os.environ.get('VIDEO_TRANSLATOR_RUNTIME_DIR', '')
    state = Path(configured)
    store = service.manager.root
    if (not configured or not state.is_absolute() or not store.is_absolute()
            or not state.is_dir() or not store.is_dir()
            or state.is_symlink() or store.is_symlink()
            or state.resolve() == store.resolve()
            or state.resolve().parent != store.resolve().parent):
        raise ValueError('Expected separate sibling store and private runtime profile')
    if any(hasattr(owner, name) for name in ('runtime_model_manager', '_private_qwen_ui', '_private_qwen_queue')):
        raise ValueError('Private startup must precede model/UI construction')
    adapter = PrivateQwenUIAdapter(service)
    owner.runtime_model_manager = service.manager
    owner._private_qwen_ui = adapter
    owner._private_qwen_queue = adapter.controller
    return state / 'private-qwen-settings.json'


class PrivateQwenUIAdapter:
    def __init__(self, service):
        self.controller = PrivateQwenQueueController(service)
        self.service = service
        self._selection = None
        self._reference = None
        self._transcript = ''

    @property
    def selection(self):
        return dict(self._selection) if self._selection is not None else None

    @staticmethod
    def _check_stop(stop):
        if not isinstance(stop, threading.Event) or stop.is_set():
            raise LocalTTSError('CANCELLED', 'Операция Qwen отменена')

    def clear(self):
        self._selection = self._reference = None
        self._transcript = ''

    def install(self, engine, runtime_archive, source_archive, model_dir, *, confirmed, stop, progress):
        if confirmed is not True:
            raise LocalTTSError('LICENSE_REQUIRED', 'Необходимо принять условия модели')
        if engine not in ('qwen_custom', 'qwen_base') or any(p is None for p in (runtime_archive, source_archive, model_dir)):
            raise LocalTTSError('MODEL_INTEGRITY', 'Нужны локальные проверяемые пакеты Qwen')
        self._check_stop(stop)
        # Each component uses its existing verified transaction. If a later
        # component fails, earlier verified components remain reusable; no ready
        # result or model-license receipt is fabricated for an incomplete install.
        with self.service.manager._exclusive_model_operation():
            progress('Qwen: проверка и установка исходников worker…')
            self.service.install_source(source_archive, cancelled=stop.is_set, repair=True)
            self._check_stop(stop)
            progress('Qwen: проверка и установка runtime…')
            self.service.install_runtime(runtime_archive, cancelled=stop.is_set, repair=True)
            self._check_stop(stop)
            progress('Qwen: установка модели…')
            previous_percent = -1
            def model_progress(done, total):
                nonlocal previous_percent
                percent = done * 100 // max(total, 1)
                if percent != previous_percent:
                    previous_percent = percent
                    progress(f'Qwen: модель {percent}% ({done}/{total} байт)')
            self.service.install_model(engine, source_dir=Path(model_dir), confirmed=True, cancelled=stop.is_set,
                                       progress_cb=model_progress)
            # Publication is the commit point of the last component. Do not
            # report cancellation after it as if the installation had rolled back.
            state = self.service.status(engine)
            if any(state.get(k) != 'verified' for k in ('model_files', 'runtime', 'source')) or state.get('license_accepted') is not True:
                raise LocalTTSError('MODEL_INTEGRITY', 'Проверка установленного комплекта Qwen не пройдена')
            return state

    def _accept(self, selection, stop, *, reference=None, transcript=''):
        self._check_stop(stop)
        self.service.job(selection, 'Проверка выбранного голоса', reference=reference,
                         transcript=transcript, cancelled=stop.is_set)
        self._check_stop(stop)
        self._selection, self._reference, self._transcript = dict(selection), reference, transcript
        return self.selection

    def select_custom(self, voice, stop):
        self._check_stop(stop)
        return self._accept(self.service.select('qwen_custom', voice), stop)

    def select_base(self, reference, transcript, *, confirmed, stop):
        self._check_stop(stop)
        if confirmed is not True:
            raise LocalTTSError('REFERENCE_REQUIRED', 'Права на голос не подтверждены')
        state = self.service.status('qwen_base', cancelled=stop.is_set)
        if any(state.get(k) != 'verified' for k in ('model_files', 'runtime', 'source')) or state.get('license_accepted') is not True:
            raise LocalTTSError('MODEL_INTEGRITY', 'Сначала установите и проверьте компоненты Qwen Base')
        selection = self.service.grant_reference(reference, transcript, confirmed=True, cancelled=stop.is_set)
        return self._accept(selection, stop, reference=reference, transcript=transcript)

    def preview(self, directory, text, settings, speed, stop):
        self._check_stop(stop)
        if self._selection is None:
            raise LocalTTSError('MODEL_IDENTITY', 'Сначала выберите голос Qwen')
        return self.service.preview(self.selection, directory, text, settings, speed, stop,
                                    reference=self._reference, transcript=self._transcript)

    def play_preview(self, text, settings, speed, stop):
        from videotranslator.ui.voice_preview import _playing
        if not _playing.acquire(blocking=False):
            raise LocalTTSError('BUSY', 'Другой образец уже воспроизводится')
        try:
            import winsound
            with tempfile.TemporaryDirectory(prefix='vt_qwen_sample_') as folder:
                audio = self.preview(folder, text, settings, speed, stop)
                with wave.open(audio, 'rb') as wav:
                    seconds = wav.getnframes() / wav.getframerate()
                self._check_stop(stop)
                winsound.PlaySound(audio, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                try:
                    stop.wait(seconds + .25)
                finally:
                    winsound.PlaySound(None, 0)
                self._check_stop(stop)
        finally:
            _playing.release()

    def new_batch(self, files, output_dir, settings):
        selection = self.selection
        if selection is None or settings.get('target_language') != 'ru':
            raise LocalTTSError('MODEL_IDENTITY', 'Для Qwen выберите русский язык и голос')
        settings = dict(settings, voice=selection['voice'], audio=dict(settings['audio'], voice_mode=selection['engine']))
        batch = create_batch_recovery_state(files, output_dir, settings, _private_qwen_selection=selection)
        self.controller.bind(batch, reference=self._reference, transcript=self._transcript)
        return batch

    def rebind(self, batch, *, reference=None, transcript='', stop):
        self._check_stop(stop)
        selection = private_qwen_selection(batch)
        if selection is None:
            raise LocalTTSError('MODEL_IDENTITY', 'Задача не относится к Qwen')
        self.service.job(selection, 'Проверка восстановления', reference=reference,
                         transcript=transcript, cancelled=stop.is_set)
        self._check_stop(stop)
        self.controller.bind(batch, reference=reference, transcript=transcript)


def _reference_inputs(owner, *, grant=False):
    """Native-only inputs: never return these fields through the desktop bridge."""
    from tkinter import filedialog, simpledialog
    from videotranslator.ui import dialogs
    reference = filedialog.askopenfilename(parent=owner.root, title='Образец голоса Qwen Base',
                                           filetypes=[('WAV', '*.wav')])
    if not reference:
        return None
    transcript = simpledialog.askstring('Точный текст образца', 'Введите точный текст речи в выбранном WAV:',
                                        parent=owner.root)
    if not transcript or not transcript.strip():
        return None
    if grant and not dialogs.askyesno('Права на голос',
            'Подтверждаете, что имеете право использовать этот голос и образец для синтеза, включая коммерческое использование? '
            'Согласие относится к этому образцу и его точному тексту.', parent=owner.root):
        return None
    return Path(reference), transcript


def _run_owner_operation(owner, model_id, work, done):
    """All UI changes run on owner thread; cancellation is per operation."""
    from videotranslator.ui import dialogs
    from videotranslator.core.cancel import CancelledError
    stop = threading.Event()
    owner._private_qwen_stop = stop
    owner._private_qwen_active_model = model_id
    owner._private_qwen_operation = uuid4().hex
    owner._set_model_buttons_busy(True)
    owner.lbl_model_action.config(text='Qwen: операция…')

    def finish(result=None, error=None):
        if getattr(owner, '_private_qwen_stop', None) is not stop:
            return
        owner._private_qwen_stop = None
        owner._private_qwen_active_model = ''
        owner._private_qwen_operation = ''
        owner._set_model_buttons_busy(False)
        if getattr(owner, '_closing', False):
            return
        if error is not None:
            message = 'Qwen: операция остановлена.' if error == 'CANCELLED' else f'Qwen: операция не выполнена ({error}).'
            owner.lbl_model_action.config(text=message)
            if error != 'CANCELLED':
                dialogs.showerror('Qwen', message, parent=owner.root)
        else:
            try:
                done(result)
            except Exception as exc:
                owner.lbl_model_action.config(text=f'Qwen: операция не завершена ({type(exc).__name__}).')
        owner.refresh_ai_models()

    def progress(message):
        def apply():
            if getattr(owner, '_private_qwen_stop', None) is stop and not stop.is_set():
                owner.lbl_model_action.config(text=message)
        owner._safe_after(0, apply)

    def run():
        try:
            result = work(stop, progress)
        except CancelledError:
            owner._safe_after(0, finish, None, 'CANCELLED')
        except LocalTTSError as exc:
            owner._safe_after(0, finish, None, exc.code)
        except Exception as exc:
            # Never include paths, raw reference text, or exception messages.
            owner._safe_after(0, finish, None, type(exc).__name__)
        else:
            owner._safe_after(0, finish, result)
    try:
        threading.Thread(target=run, daemon=True, name='qwen-private-ui').start()
    except Exception as exc:
        finish(error=type(exc).__name__)


def cancel_private_operation(owner, token):
    """Cancel only the current native operation; stale WebView commands are inert."""
    stop = getattr(owner, '_private_qwen_stop', None)
    if (private_adapter(owner) is not None and type(token) is str and token
            and token == getattr(owner, '_private_qwen_operation', '') and isinstance(stop, threading.Event)):
        stop.set()
        owner.lbl_model_action.config(text='Qwen: запрошена остановка…')
        return True
    return False


def owner_model_action(owner, model_id, action):
    """Shared private Tk/WebView2 command, receiving only an action and model ID."""
    from tkinter import filedialog, simpledialog
    from videotranslator.ui import dialogs
    from videotranslator.models.local_packages import describe_local_candidates
    from videotranslator.tts.local_contract import QWEN_VOICES
    adapter = private_adapter(owner)
    engine = model_id.removeprefix('local-tts-')
    if adapter is None or engine not in ('qwen_custom', 'qwen_base'):
        raise ValueError('Private Qwen UI unavailable')
    if getattr(owner, '_model_action_running', False) or getattr(owner, '_processing', False):
        return
    # Prevent a nested native dialog from accepting another model command.
    owner._set_model_buttons_busy(True)
    work = done = None
    try:
        if action in ('install', 'update'):
            row = next(r for r in describe_local_candidates() if r['id'] == model_id)
            terms = '\n'.join(f'{name}: {url}' for name, url in row['license_terms'])
            if not dialogs.askyesno('Условия Qwen',
                    f'{row["name"]}\n{row["license_note"]}\n{terms}\n\n'
                    'Принимаете условия модели? Используются только локальные пакеты с закреплёнными хешами. '
                    'Публичный выпуск не разрешён.', parent=owner.root):
                return
            runtime = filedialog.askopenfilename(parent=owner.root, title='Проверенный архив runtime Qwen',
                                                  filetypes=[('ZIP', '*.zip')])
            if not runtime:
                return
            source = filedialog.askopenfilename(parent=owner.root, title='Проверенный архив worker Qwen',
                                                 filetypes=[('ZIP', '*.zip')])
            if not source:
                return
            model = filedialog.askdirectory(parent=owner.root, title='Локальная папка файлов модели Qwen')
            if not model:
                return
            getattr(owner, '_private_qwen_status', {}).pop(engine, None)
            work = lambda stop, progress: adapter.install(engine, runtime, source, model, confirmed=True,
                                                           stop=stop, progress=progress)
            def done(state):
                owner._private_qwen_status = {**getattr(owner, '_private_qwen_status', {}), engine: dict(state)}
                owner.lbl_model_action.config(text='Qwen: компоненты проверены; публичный выпуск закрыт.')
        elif action == 'select':
            if engine == 'qwen_custom':
                voice = simpledialog.askstring('Голос Qwen CustomVoice', 'Выберите ID голоса:\n' + ', '.join(QWEN_VOICES),
                                                parent=owner.root)
                if voice is None:
                    return
                voice = voice.strip().lower()
                if voice not in QWEN_VOICES:
                    dialogs.showerror('Qwen', 'Неизвестный голос.', parent=owner.root)
                    return
                work = lambda stop, progress: adapter.select_custom(voice, stop)
            else:
                inputs = _reference_inputs(owner, grant=True)
                if inputs is None:
                    return
                work = lambda stop, progress: adapter.select_base(*inputs, confirmed=True, stop=stop)
            def done(selection):
                owner.lbl_model_action.config(text=f'Qwen: выбран {selection["voice"]}. Следующий перевод — приватный Qwen.')
        elif action == 'preview':
            if (adapter.selection or {}).get('engine') != engine:
                dialogs.showinfo('Qwen', 'Сначала выберите голос этой модели.', parent=owner.root)
                return
            text = simpledialog.askstring('Прослушивание Qwen', 'Текст для образца (до 400 символов):',
                                          initialvalue='Здравствуйте! Это образец русской речи.', parent=owner.root)
            if text is None:
                return
            if not text.strip() or len(text) > 400:
                dialogs.showerror('Qwen', 'Введите от 1 до 400 символов.', parent=owner.root)
                return
            settings = owner._get_audio_settings()
            work = lambda stop, progress: adapter.play_preview(text, settings, 1.0, stop)
            done = lambda _: owner.lbl_model_action.config(text='Qwen: прослушивание завершено.')
        elif action == 'clear':
            adapter.clear()
            owner.lbl_model_action.config(text='Qwen: выбор снят. Используется обычный выбранный голос.')
            owner.refresh_ai_models()
            return
        else:
            raise ValueError('Private Qwen UI action')
    finally:
        # _run_owner_operation takes ownership of the busy flag below. No
        # deferred callback can interleave between these two owner-thread calls.
        owner._set_model_buttons_busy(False)
    if work is not None:
        _run_owner_operation(owner, model_id, work, done)


def owner_rebind_task(owner, adapter, task_id, batch):
    """Retry of a saved private task must revalidate exact pins and grant."""
    from videotranslator.ui import dialogs
    selection = private_qwen_selection(batch)
    if selection is None or getattr(owner, '_processing', False) or getattr(owner, '_model_action_running', False):
        return
    owner._set_model_buttons_busy(True)
    try:
        if selection['engine'] == 'qwen_base':
            inputs = _reference_inputs(owner)
            if inputs is None:
                return
        else:
            if not dialogs.askyesno('Восстановить Qwen', f'Повторно привязать голос {selection["voice"]} к выбранной задаче?', parent=owner.root):
                return
            inputs = (None, '')
    finally:
        owner._set_model_buttons_busy(False)
    def work(stop, progress):
        adapter.rebind(batch, reference=inputs[0], transcript=inputs[1], stop=stop)
        if stop.is_set():
            adapter.controller.discard(task_id)
            raise LocalTTSError('CANCELLED', 'Повторная привязка отменена')
        return stop
    def done(stop):
        if stop.is_set():
            adapter.controller.discard(task_id)
            owner.lbl_model_action.config(text='Qwen: повторная привязка отменена.')
            return
        owner._private_qwen_queue = adapter.controller
        if owner._retry_selected_task(_private_task_id=task_id, _private_batch=batch):
            owner.lbl_model_action.config(text='Qwen: повторная привязка проверена.')
        else:
            adapter.controller.discard(task_id)
            owner.lbl_model_action.config(text='Qwen: задача изменилась или очередь не сохранена.')
    _run_owner_operation(owner, 'local-tts-' + selection['engine'], work, done)
