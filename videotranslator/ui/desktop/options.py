"""Validated bindings to the existing settings, model catalogue and voice sampler."""
from __future__ import annotations

import queue
import threading
from tkinter import messagebox

from videotranslator.config import (MODELS_MAP, SPEECH_SPEED_LIMITS, get_voice_options,
                                    get_language_labels, APP_DIAGNOSTIC_VERSION)
from videotranslator.models.catalog import get_catalog, voice_choices
from videotranslator.subtitles import FONTS, options
from videotranslator.translation.context import TOPIC_PROFILES
from videotranslator.tts.pronunciation import parse_pronunciation, russian_speech
from videotranslator.sync.pause import normalize_tts_text
from videotranslator.ui.voice_preview import _play
from videotranslator.ui.mixer_settings import mixer_form, mark_custom, set_mixer_option

SWITCHES = {"auto":"var_auto_ru","keep":"var_keep","review":"var_review","denoise":"var_denoise",
            "hybrid":"var_hybrid_local_first","reserve":"var_local_piper_fallback",
            "autoPairs":"var_auto_install_argos","check":"var_auto_update_local_ai"}
RANGES = {"bg":("var_volume",0,100),"dub":("var_voice_volume",50,150),"high":("var_highpass",0,220),
          "low":("var_lowpass",0,16000),"lufs":("var_loudness",-24,-12)}
SPEEDS = [f"{v:.2f}" for v in SPEECH_SPEED_LIMITS]


def read_form(a):
    prefs = {k:bool(getattr(a,v).get()) for k,v in SWITCHES.items()}
    prefs.update({k:int(float(getattr(a,v[0]).get())) for k,v in RANGES.items()})
    prefs.update(mixer_form(a))
    mode = a.var_translation_quality.get() if hasattr(a,"var_translation_quality") else "fast"
    return dict(prefs,translationQuality=mode, subtitles=options(getattr(a,"subtitles",None)),
                captionFonts=list(FONTS),
                translationProfile=a.var_translation_profile.get() if hasattr(a,"var_translation_profile") else "auto",
                contextOnlineConsent=(mode == "smart" and hasattr(a,"var_translation_context_online_consent")
                                      and a.var_translation_context_online_consent.get() is True),
                light=a.light_theme,notify=a.show_notifications,folder=a.var_output_dir.get(),
                lang=a.combo_language.get(),quality=a.combo_model.get(),speed=a.combo_speed.get(),
                edge=a.combo_voice.get(),local=a._preferred_piper_voice_id(),policy=getattr(a,"voice_mode","auto"),
                pron=getattr(a,"pronunciation",""),languages=get_language_labels(),models=list(MODELS_MAP),
                voices={k:list(get_voice_options(k)) for k in get_language_labels()},speeds=SPEEDS,
                version=APP_DIAGNOSTIC_VERSION)


def set_option(a, item):
    if not isinstance(item, list) or len(item)!=2:
        raise ValueError("setting")
    k,v = item
    if k in SWITCHES and type(v) is bool:
        getattr(a,SWITCHES[k]).set(v)
        if k=="auto":
            a._show_translation_mode()
        if k=="keep":
            mark_custom(a)
            a._apply_keep_state(False)
    elif k in RANGES:
        var,lo,hi=RANGES[k]
        if type(v) is not int or not lo<=v<=hi:
            raise ValueError(k)
        getattr(a,var).set(v)
        if k in ("bg", "dub"):
            mark_custom(a)
            if k == "bg" and hasattr(a, "lbl_vol"):
                a.lbl_vol.config(text=f"Громкость оригинала: {v}%")
            elif k == "dub" and hasattr(a, "lbl_voice_vol"):
                a.lbl_voice_vol.config(text=f"Громкость новой озвучки: {v}%")
    elif k in ("mixPreview", "mixDuck", "mixPreset"):
        set_mixer_option(a, k, v)
    elif k in ("light","notify") and type(v) is bool:
        if k=="light":
            a.light_theme=v
            from videotranslator.ui.surfaces import style_monitor, titlebar
            titlebar(a.root, light=v)
            storage = getattr(a, "_storage_window", None)
            if storage is not None and storage.winfo_exists():
                style_monitor(storage, a.root)
            notices = getattr(a.root, "_translation_notifications", None)
            if notices and notices.window.winfo_exists():
                notices.refresh_theme()
            for monitor in getattr(a, "_task_detail_windows", {}).values():
                if monitor.exists():
                    style_monitor(monitor.window, a.root)
        else:
            a.show_notifications=v
    elif k=="subtitles" and isinstance(v, dict):
        a.subtitles = options(v, strict=True)
        if a.combo_language.get() != "Русский":
            a.subtitles["mode"] = "orig"
    elif k=="lang" and v in get_language_labels():
        a.combo_language.set(v)
        a._refresh_voice_list(v)
        if v!="Русский":
            a.subtitles = dict(options(getattr(a, "subtitles", None)), mode="orig")
        if v!="Русский" and a.voice_mode=="piper":
            a.voice_mode="auto"
    elif k=="edge" and v in get_voice_options(a.combo_language.get()):
        a.combo_voice.set(v)
    elif k=="ruEdge" and v in get_voice_options("Русский"):
        a.combo_language.set("Русский")
        a._refresh_voice_list("Русский",get_voice_options("Русский")[v])
        a.voice_mode="edge"
    elif k in ("local","piper") and v in a._piper_voice_label_to_id.values():
        a._set_preferred_piper_voice_id(v)
        if k=="piper":
            if a.combo_language.get()!="Русский":
                a.combo_language.set("Русский")
                a._refresh_voice_list("Русский")
            a.voice_mode="piper"
    elif k=="policy" and v in ("auto","edge","piper"):
        a.voice_mode=v
    elif k=="translationQuality" and v in ("offline","fast","smart","max"):
        a.var_translation_quality.set(v)
    elif k=="translationProfile" and isinstance(v,str) and v in TOPIC_PROFILES and hasattr(a,"var_translation_profile"):
        a.var_translation_profile.set(v)
    elif k=="contextOnlineConsent" and type(v) is bool and hasattr(a,"var_translation_context_online_consent"):
        if v and (not hasattr(a,"var_translation_quality") or a.var_translation_quality.get() != "smart"):
            raise ValueError(k)
        a.var_translation_context_online_consent.set(v)
    elif k=="quality" and v in MODELS_MAP:
        a.combo_model.set(v)
    elif k=="speed" and v in SPEEDS:
        a.combo_speed.set(v)
    elif k=="pron" and isinstance(v,str):
        parse_pronunciation(v)
        a.pronunciation=v
    else:
        raise ValueError("option")
    if k in RANGES or k in ("pron","subtitles"):
        a._schedule_settings_save()
    else:
        a.save_settings()


def read_catalog(a):
    tree = a.ai_models_tree
    items=[]
    for row in get_catalog():
        if row.get("type") == "translation":
            continue
        k=row["id"]
        vals=tree.item(k,"values") if tree.exists(k) else ()
        status=vals[5] if len(vals)>5 else "Недоступно"
        items.append(dict(id=k,name=row["name"],kind=row["type"],status=status,
            engine=row["engine"],choices=voice_choices(row),
            removable=row["type"]=="voice" and status not in ("Не установлено","Недоступно"),
            update=k in getattr(a,"_model_updates",{}), available=status in ("Установлено","Есть обновление"),size=row.get("size_note") or f"{row.get('size_download_mb',0):g} МБ",
            disk=row.get("size_disk_mb",0),quality=row.get("quality",""),license=row.get("license_note","")))
    from ..speech_models import catalog
    speech = catalog(a._node_release) if hasattr(a, "_node_release") else catalog()
    for model in speech:
        model["update"] = (model["newer"] if model["id"] == "node"
                           else model["id"] in getattr(a, "_asr_updates", {}))
    return {"items":items,"speech":speech,"path":str(a.runtime_model_manager.root)}


def model_action(a, data):
    if not isinstance(data,list) or len(data)!=2:
        raise ValueError("model")
    op,k=data
    rows={r["id"]:r for r in get_catalog()}
    if k not in rows or rows[k]["type"] == "translation" or not a.ai_models_tree.exists(k) or op not in ("verify","remove","install","update","unplan"):
        raise ValueError("catalog")
    pending=a.__dict__.setdefault("_requested_model_installs",[])
    if op=="unplan":
        if (k,"") in pending:
            pending.remove((k,""))
        return
    if op=="install" and a._processing:
        if (k,"") not in pending and messagebox.askyesno("Установить после задачи?",
             f"{rows[k]['name']}\n{rows[k].get('size_note') or str(rows[k].get('size_download_mb'))+' МБ'}\n"
             "Загрузка начнётся после завершения текущего задания.",parent=a.root):
            pending.append((k,""))
            a.lbl_model_action.config(text="Установка запланирована на перерыв между задачами.")
            if not a._processing:
                a._schedule_task_dispatch(10)
        return
    a.ai_models_tree.selection_set(k)
    a._model_action(op)


class Samples:
    audio = None

    def stop_audio(self):
        if self.audio:
            self.audio[1].set()

    def play_audio(self, data):
        if self.audio:
            self.stop_audio()
            return
        a=self.app
        if not isinstance(data,dict):
            raise ValueError("sample")
        engine,key,text,speed=(data[k] for k in ("engine","key","text","speed"))
        if not isinstance(text,str) or len(text)>400 or speed not in ["1.00",*SPEEDS]:
            raise ValueError("sample")
        if data.get("review"):
            if not self.review or self.review.token!=data["review"] or not a._active_translator:
                raise ValueError("review")
            settings=dict(a._active_translator.audio_settings)
            key=settings.get("preferred_piper_voice","piper-dmitri-ru") if engine=="piper" else a._active_translator.selected_voice
        else:
            settings=a._get_audio_settings()
            if engine=="edge":
                key=get_voice_options("Русский").get(key)
        sample=normalize_tts_text(russian_speech(text.strip(),settings.get("pronunciation","")))
        if not sample or len(sample)>400:
            self.post("audio",[False,"Нужно от 1 до 400 знаков после замены произношения."])
            return
        if engine=="piper" and key in a._piper_voice_label_to_id.values():
            settings["preferred_piper_voice"]=key
        elif engine=="edge" and key in get_voice_options("Русский").values():
            if not messagebox.askyesno("Онлайн-озвучка Edge",
                    "Передать этот текст в Microsoft Edge для озвучки?\n\n"+sample,parent=a.root):
                self.post("audio", [False,""])
                return
        else:
            raise ValueError("voice")
        reply,stop=queue.Queue(1),threading.Event()
        th=threading.Thread(target=_play,args=(reply,stop,sample,engine,key,settings,float(speed)),
                            daemon=True,name="tts-preview")
        th.start()
        self.audio=(reply,stop)
        self.post("audio",[True,"Прослушивание…"])

    def sample_tick(self):
        if self.audio and not self.audio[0].empty():
            result=self.audio[0].get()
            self.audio=None
            self.post("audio",[False,result])
