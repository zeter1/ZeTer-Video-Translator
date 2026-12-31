import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from videotranslator.speech import whisper


class SeamTests(unittest.TestCase):
    def test_overlap_preserves_phrase_and_global_word_times(self):
        class Model:
            def __init__(self):
                self.calls=[]
            def transcribe(self,audio,**kwargs):
                offset=float(audio[0])
                self.calls.append(offset)
                words=[{"word":text,"start":lo-offset,"end":hi-offset}
                       for text,lo,hi in [(" first",28.,29.),(" ending",29.6,30.2),(" next",30.3,31.)]
                       if lo>=offset and hi<=offset+len(audio)/16000]
                return {"language":"en","text":"".join(w["word"] for w in words),
                        "segments":[{"text":"".join(w["word"] for w in words),"start":words[0]["start"],
                        "end":words[-1]["end"],"words":words}]}
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"a.wav"; p.touch()
            audio=np.arange(60*16000,dtype=np.float32)/16000
            model=Model()
            with mock.patch.object(whisper,"_load_whisper_audio",return_value=audio):
                result,features=whisper.transcribe_video(model,str(p),use_cuda=False,cancel_event=threading.Event())
        self.assertEqual(result["text"],"first ending next")
        words=[w for seg in result["segments"] for w in seg["words"]]
        self.assertEqual(len(words),3)
        self.assertAlmostEqual(words[1]["end"],30.2)
        self.assertEqual(features["boundary_context_sec"],2.)
        self.assertEqual(model.calls,[0.,28.])

    def test_matching_seam_word_removed(self):
        result={"segments":[{"text":"word again","words":[
            {"word":" word","start":1.8,"end":2.4},{"word":" again","start":2.5,"end":2.8}]}]}
        rows,_,duplicates=whisper._whisper_core_segments(result,28,30,60,True,
            [{"word":"word","start":29.8,"end":30.4}])
        self.assertEqual(duplicates,1)
        self.assertEqual(rows[0]["text"],"again")
