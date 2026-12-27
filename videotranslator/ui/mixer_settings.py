"""Shared manual mixer form contract for Tk and desktop; no rendering or IO."""
from __future__ import annotations

# Stable persisted keys; labels are presentation only.
MIX_PRESETS = {
    "translation": (False, 0, 100),
    "interview": (True, 20, 110),
    "music": (True, 60, 120),
    "film": (True, 30, 110),
    "balanced": (True, 50, 100),
}
MIX_PRESET_LABELS = {
    "custom": "Пользовательский",
    "translation": "Только перевод",
    "interview": "Интервью",
    "music": "Музыкальные уроки",
    "film": "Фильмы и сериалы",
    "balanced": "Сбалансированный",
}
MIX_DUCK_LABELS = {
    "legacy": "Автоматически (прежний режим)",
    "on": "Приглушать оригинал во время речи",
    "off": "Не приглушать оригинал",
}


def _get(app, name, default):
    variable = getattr(app, name, None)
    return variable.get() if variable is not None else default


def mixer_form(app):
    preview = _get(app, "var_mix_preview", False) is True
    duck = _get(app, "var_mix_duck", "legacy")
    if not isinstance(duck, str) or duck not in MIX_DUCK_LABELS:
        duck = "legacy"
    preset = _get(app, "var_mix_preset", "custom")
    if not isinstance(preset, str) or preset not in MIX_PRESET_LABELS:
        preset = "custom"
    if preset != "custom" and MIX_PRESETS[preset] != (
            bool(app.var_keep.get()), int(app.var_volume.get()), int(app.var_voice_volume.get())):
        preset = "custom"
    return dict(mixPreview=preview, mixDuck=duck, mixPreset=preset)


def mixer_audio_overrides(app):
    form = mixer_form(app)
    result = {}
    if form["mixPreview"]:
        result.update(voice_artifact_version=1, mix_preview=True)
    if form["mixDuck"] != "legacy":
        result["duck_original"] = form["mixDuck"] == "on"
    return result


def _sync_labels(app):
    form = mixer_form(app)
    if hasattr(app, "var_mix_preset_label"):
        app.var_mix_preset_label.set(MIX_PRESET_LABELS[form["mixPreset"]])
    if hasattr(app, "var_mix_duck_label"):
        app.var_mix_duck_label.set(MIX_DUCK_LABELS[form["mixDuck"]])


def restore_mixer_form(app, data):
    if not hasattr(app, "var_mix_preview"):
        return
    app.var_mix_preview.set(data.get("mix_preview") is True)
    duck = data.get("mix_duck", "legacy")
    app.var_mix_duck.set(duck if isinstance(duck, str) and duck in MIX_DUCK_LABELS else "legacy")
    preset = data.get("mix_preset", "custom")
    app.var_mix_preset.set(preset if isinstance(preset, str) and preset in MIX_PRESET_LABELS else "custom")
    app.var_mix_preset.set(mixer_form(app)["mixPreset"])
    _sync_labels(app)


def mark_custom(app):
    if hasattr(app, "var_mix_preset"):
        app.var_mix_preset.set("custom")
        _sync_labels(app)


def set_mixer_option(app, key, value):
    if not hasattr(app, "var_mix_preview"):
        raise ValueError(key)
    if key == "mixPreview" and type(value) is bool:
        app.var_mix_preview.set(value)
    elif key == "mixDuck" and isinstance(value, str) and value in MIX_DUCK_LABELS:
        app.var_mix_duck.set(value)
    elif key == "mixPreset" and isinstance(value, str) and value in MIX_PRESET_LABELS:
        if value != "custom":
            keep, bg, dub = MIX_PRESETS[value]
            app.var_keep.set(keep)
            app.var_volume.set(bg)
            app.var_voice_volume.set(dub)
            app.lbl_vol.config(text=f"Громкость оригинала: {bg}%")
            app.lbl_voice_vol.config(text=f"Громкость новой озвучки: {dub}%")
            # Preserve the instrumental bed for music by default; still editable.
            if value == "music":
                app.var_mix_duck.set("off")
            app._apply_keep_state(False)
        app.var_mix_preset.set(value)
    else:
        raise ValueError(key)
    _sync_labels(app)
