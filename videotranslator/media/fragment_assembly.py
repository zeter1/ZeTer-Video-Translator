"""Candidate orchestration of durable video-only fragments and continuous audio."""
import json
from math import isfinite, lcm
import os
from pathlib import Path
import shutil
import tempfile
import time

from videotranslator.config import SAMPLE_RATE
from videotranslator.core.paths import get_translation_checkpoints_dir
from videotranslator.media.process import filter_script_args
from videotranslator.media.fragment_render import (probe_index, render_command,
    validate_video, concat_manifest, _color)
from videotranslator.recovery.fragment_plan import plan_cfr, slice_runs, UnsupportedTimeline
from videotranslator.recovery.fragments import FragmentStore
from videotranslator.recovery.completion import register_checkpoint_cleanup
from videotranslator.recovery.stages import _identity, MIN_STAGE_RECOVERY_FREE_BYTES
from videotranslator.sync.pause import make_audio_filter_script_for_pauses

# Limit lost footage to one minute per incomplete fragment. Tune using
# representative real workload evidence before accepting the release gate.
FRAGMENT_SECONDS = 60
VERSION = 4


def build_fragmented_candidate(ffmpeg, ffprobe, source, master, temp_dir, output_path,
                               source_timing, pauses, video_dur, final_dur, keep_original,
                               orig_vol_pct, audio_stream_index, duck_original, encoder_args,
                               timeout, runner, cancel_event=None, diagnostic=None, *, mix_plan=None):
    """Return a fully validated candidate, not a published file.

    Exceptions are handled by the legacy assembler's explicit fallback boundary.
    The caller owns final publication. Checkpoints survive until queue commit.
    """
    if mix_plan is not None:
        mix_plan.assert_current(source, master)
    deadline = time.monotonic() + timeout
    def remaining():
        left = int(deadline - time.monotonic())
        if left <= 0:
            raise TimeoutError("fragment assembly deadline expired")
        return left

    def execute(cmd, **kwargs):
        result = runner(cmd, timeout=remaining(), cancel_event=cancel_event, **kwargs)
        if result.returncode:
            raise ValueError("fragment command failed: " + (result.stderr or "")[-1000:])
        return result

    def emit(event, **details):
        if diagnostic:
            diagnostic(event, **details)

    if Path(source).suffix.lower() not in (".mp4", ".m4v") or encoder_args[1] not in ("h264_nvenc", "libx264"):
        raise UnsupportedTimeline("unproved container or encoder")
    identity = _identity(Path(source))
    emit("fragment_probe_started")
    index = probe_index(ffprobe, source, timeout=remaining(), cancel_event=cancel_event, runner=runner)
    video = source_timing.get("video") or {}
    if video.get("index") != index.stream_index or video.get("start_time") != 0:
        raise UnsupportedTimeline("selected video mismatch or offset")
    if keep_original:
        selector = str(audio_stream_index) if audio_stream_index is not None else "a:0"
        result = execute([ffprobe,"-v","error","-select_streams",selector,
                          "-show_entries","stream=index,codec_type,start_time,duration",
                          "-of","json",str(source)])
        streams = json.loads(result.stdout).get("streams", [])
        if len(streams) != 1 or streams[0].get("codec_type") != "audio":
            raise UnsupportedTimeline("unproved selected audio timing")
        audio = streams[0]
        start, duration = float(audio["start_time"]), float(audio["duration"])
        tolerance = 1 / float(index.rate)
        if mix_plan is None:
            # Preserve the legacy admission contract unchanged.
            if start != 0 or abs(duration - video_dur) > tolerance:
                raise UnsupportedTimeline("unproved selected audio timing")
        else:
            # Neutral audio-only and full Pause Sync graphs both use
            # aresample:first_pts=0 before trimming the original timeline.
            # Admit a delayed stream only when the exact selected stream and
            # its nonnegative offset agree with the immutable plan, the
            # container starts at zero, and audio reaches the video tail.
            # Other timelines retain the explicit full-encode fallback.
            if (audio.get("index") != mix_plan.audio_stream_index
                    or mix_plan.audio_start is None or mix_plan.audio_offset is None
                    or not all(isfinite(x) for x in
                               (start, duration, mix_plan.audio_start, mix_plan.audio_offset))
                    or start < 0 or duration <= 0
                    or float(source_timing.get("format_start_time", 0.0)) != 0.0
                    or abs(start - mix_plan.audio_start) > 0.000001
                    or abs(start - mix_plan.audio_offset) > 0.000001
                    or abs(start + duration - video_dur) > tolerance):
                raise UnsupportedTimeline("unproved neutral selected audio timing")
    if _identity(Path(source)) != identity:
        raise UnsupportedTimeline("source changed during probe")
    # A container can end on the final audio packet after its last picture.
    # Only reconcile a small, independently verified tail, never hide missing video.
    picture_end = float(index.count / index.rate)
    if (abs(float(video_dur) - picture_end) > 2 / float(index.rate)
            or abs(float(video.get("duration") or 0) - picture_end) > 0.00001):
        raise UnsupportedTimeline("unproved video tail")
    picture_pauses = []
    for p in pauses:
        at = float(p["at"])
        if not 0 <= at <= float(video_dur):
            raise UnsupportedTimeline("invalid media pause")
        picture_pauses.append(dict(p, at=min(at, picture_end)))
    plan = plan_cfr(picture_pauses, picture_end, final_dur, index.rate, index.time_base,
                    (i*index.step for i in range(index.count)), index.count)
    total = sum(r.count for r in plan)
    chunk = max(1, int(FRAGMENT_SECONDS * index.rate))
    intervals = [(start,min(start+chunk,total)) for start in range(0,total,chunk)]
    version = execute([ffmpeg,"-version"]).stdout.splitlines()[0]
    contract = dict(version=VERSION, ffmpeg=version, encoder=list(encoder_args),
                    stream=index.stream_index, rate=str(index.rate), time_base=str(index.time_base),
                    source_color=index.color,
                    pauses=pauses, duration=video_dur, final_duration=final_dur,
                    selected_audio=audio_stream_index, keep_original=keep_original,
                    original_volume=orig_vol_pct, duck_original=duck_original,
                    plan=[(r.source_start,r.count,r.step) for r in plan])
    legacy_contract = None
    if mix_plan is not None:
        # Keep the historical key usable at its original location, but bind
        # new fragment checkpoints to the master bytes rather than its path.
        legacy_contract = dict(contract, neutral_mix_plan=mix_plan.contract())
        contract["neutral_mix_plan"] = mix_plan.fragment_contract()
    store = FragmentStore(get_translation_checkpoints_dir()/"stage-recovery-v1",
                          source,master,contract,intervals,cancel_event,
                          legacy_contract=legacy_contract)
    if mix_plan is not None:
        mix_plan.assert_current(source, master)
    if store.stage.identity != identity:
        raise UnsupportedTimeline("source changed before recovery initialization")
    emit("fragment_path_selected", fragments=len(intervals), frames=total, encoder=encoder_args[1])
    fingerprint = None
    parts=[]; reused=0
    def report(frames, speed="?"):
        emit("video_encode_progress", encoded_seconds=float(frames/index.rate),
             frame=frames, speed=speed)

    def validate(path, count, previous):
        fingerprint = validate_video(ffprobe,path,index.rate,count,previous,timeout=remaining(),
                                     cancel_event=cancel_event,runner=runner)
        if (fingerprint["width"],fingerprint["height"]) != (index.width,index.height):
            raise ValueError("fragment dimensions changed")
        if any(value is not None and _color(fingerprint.get(key)) != value
               for key, value in index.color):
            raise UnsupportedTimeline("fragment color metadata changed")
        return fingerprint

    # Unique local scratch; only the completed mux candidate escapes this scope.
    with tempfile.TemporaryDirectory(prefix="vt-fragment-work-",dir=temp_dir) as work:
        work=Path(work)
        for i,(start,end) in enumerate(intervals):
            store._check()
            count=end-start
            path=store.load(i)
            if path is not None:
                fingerprint=validate(path,count,fingerprint)
                reused+=1
                emit("fragment_reused",index=i,frames=count)
            else:
                estimate=max(1024*1024,int(os.path.getsize(source)*count/index.count*2))
                with store.temporary(estimate) as temp:
                    script=work/"render.txt"
                    cmd,graph=render_command(ffmpeg,source,temp,script,index,slice_runs(plan,start,end),encoder_args)
                    script.write_text(graph,encoding="ascii")
                    progress=work/"progress.txt"
                    progress.unlink(missing_ok=True)
                    def heartbeat(event,**details):
                        if event=="video_encode_progress":
                            report(start+min(count,max(0,int(details.get("frame",0)))),details.get("speed","?"))
                        elif event=="video_encode_timeout":
                            emit(event, fragment_index=i, **details)
                    execute([cmd[0],"-nostats","-progress",str(progress),*cmd[1:]],heartbeat_cb=heartbeat)
                    checked=validate(temp,count,fingerprint)
                    path=store.commit(i,temp,lambda path,interval:checked)
                    fingerprint=checked
                emit("fragment_encoded",index=i,frames=count)
            parts.append((path,count))
            report(end)
        store._check()
        video_bytes=sum(path.stat().st_size for path,_ in parts)
        audio_bytes=int(final_dur*32000)+1024*1024
        peak=2*(video_bytes+audio_bytes)+audio_bytes
        store.stage._ensure_capacity(peak)
        for folder in (Path(temp_dir),Path(output_path).parent):
            while not folder.exists():
                folder=folder.parent
            if shutil.disk_usage(folder).free < peak+MIN_STAGE_RECOVERY_FREE_BYTES:
                raise OSError("insufficient free space for audio/mux/publication")
        emit("fragment_finalizing",phase="audio",reused=reused,fragments=len(intervals))
        audio=work/"audio.m4a"
        script=make_audio_filter_script_for_pauses(str(work),pauses,video_dur,final_dur,
                  keep_original,orig_vol_pct,audio_stream_index=audio_stream_index,duck_original=duck_original,
                  **({"mix_plan": mix_plan} if mix_plan is not None else {}))
        execute([ffmpeg,"-v","error","-nostdin","-y","-i",source,"-i",master,
                 *filter_script_args(ffmpeg, script),"-map","[aout]","-vn","-c:a","aac",
                 "-b:a","192k","-ar",str(SAMPLE_RATE),"-ac","2","-t",f"{final_dur:.3f}",str(audio)])
        store._check()
        # Admission is rechecked using actual encoded bytes, not just estimates.
        actual_audio = audio.stat().st_size
        remaining_peak = 2 * (video_bytes + actual_audio)
        store.stage._ensure_capacity(remaining_peak)
        for folder in (Path(temp_dir), Path(output_path).parent):
            while not folder.exists():
                folder = folder.parent
            if shutil.disk_usage(folder).free < remaining_peak + MIN_STAGE_RECOVERY_FREE_BYTES:
                raise OSError("insufficient free space after audio encoding")
        emit("fragment_finalizing",phase="mux",reused=reused,fragments=len(intervals))
        fd,name=tempfile.mkstemp(prefix=".fragment-join-",suffix=".ffconcat",dir=store.root)
        manifest=Path(name)
        candidate=None
        try:
            with os.fdopen(fd,"w",encoding="ascii",newline="\n") as out:
                out.write(concat_manifest(parts,index.rate))
            fd,name=tempfile.mkstemp(prefix="final_build_fragments_",suffix=".mp4",dir=temp_dir)
            os.close(fd);candidate=Path(name)
            execute([ffmpeg,"-v","error","-nostdin","-y","-f","concat","-safe","1",
                     "-i",str(manifest),"-i",str(audio),"-i",source,"-map","0:v:0","-map","1:a:0",
                     "-map_metadata","2","-c","copy","-video_track_timescale",str(index.rate.numerator),
                     "-movie_timescale",str(lcm(1000,index.rate.numerator)),"-movflags","+faststart",str(candidate)])
            validate(candidate,total,fingerprint)
            store._check()
            # A different-volume publication may require one more full copy.
            actual_candidate = candidate.stat().st_size
            store.stage._ensure_capacity(actual_candidate)
            folder = Path(output_path).parent
            while not folder.exists():
                folder = folder.parent
            if shutil.disk_usage(folder).free < actual_candidate + MIN_STAGE_RECOVERY_FREE_BYTES:
                raise OSError("insufficient free space after mux")
            emit("fragment_assembly_complete",fragments=len(intervals),frames=total,
                 reused=reused,encoded=len(intervals)-reused)
            register_checkpoint_cleanup(store.root, [p for i in range(len(intervals)) for p in store._paths(i)])
            return str(candidate)
        except BaseException:
            if candidate is not None:
                candidate.unlink(missing_ok=True)
            raise
        finally:
            store._safe_root()
            manifest.unlink(missing_ok=True)
