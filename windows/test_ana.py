import os
import sys
import tempfile
import unittest
import numpy as np

WIN_DIR = os.path.dirname(os.path.abspath(__file__))
if WIN_DIR not in sys.path:
    sys.path.insert(0, WIN_DIR)

from audio_engine import DoubleClapDetector, WindowsAudioEngine, is_wake_phrase
from commands_win import WindowsCommandRouter
from config import DEFAULT_CONFIG
from diagnostics import format_diagnostics_report, run_diagnostics
from dictation import DictationController
from intent_learner import AdaptiveIntentLearner
from local_brain import ALLOWLISTED_INTENTS, OllamaLocalBrain
from memory_store import MemoryStore
from pc_index import PcResourceIndex
from stt_whisper import FasterWhisperAdapter
from text_inserter import TextInserter
from transcript_processor import process_transcript
from tts_piper import PiperTtsAdapter
from vocabulary import VocabularyManager
from voice_profile import VoiceProfileManager


class AnaWindowsTests(unittest.TestCase):
    def test_wake_phrase(self):
        self.assertFalse(is_wake_phrase("hey"))
        self.assertFalse(is_wake_phrase("hey hey"))
        self.assertTrue(is_wake_phrase("hey ana"))
        self.assertTrue(is_wake_phrase("hey anna"))
        self.assertTrue(is_wake_phrase("hi ana"))
        self.assertTrue(is_wake_phrase("ok ana"))
        self.assertTrue(is_wake_phrase("hey assistant"))
        self.assertFalse(is_wake_phrase("ok"))
        self.assertFalse(is_wake_phrase("oh"))
        self.assertFalse(is_wake_phrase("ah"))
        self.assertFalse(is_wake_phrase("hello world"))

        quiet = np.full(1600, 200, dtype=np.int16)
        boosted = WindowsAudioEngine._normalize_for_stt(quiet)
        self.assertGreaterEqual(float(np.mean(np.abs(boosted))), 1000.0)

    def test_double_clap_detector(self):
        hits = []
        det = DoubleClapDetector(min_ms=150, max_ms=900, sensitivity=0.6, cooldown_ms=2000, on_double_clap=lambda: hits.append(1))
        quiet = np.full(320, 20, dtype=np.int16)
        for i in range(20):
            det.process_frame(quiet, now_ms=1000 + i * 20)

        clap = np.full(320, 30, dtype=np.int16)
        clap[:60:2] = 14000
        clap[1:60:2] = -14000

        det.process_frame(clap, now_ms=2000)
        for i in range(1, 15):
            det.process_frame(quiet, now_ms=2000 + i * 20)
        det.process_frame(clap, now_ms=2400)
        self.assertEqual(len(hits), 1)
        # Cooldown rejects immediate repeat
        det.process_frame(clap, now_ms=2700)
        det.process_frame(clap, now_ms=3000)
        self.assertEqual(len(hits), 1)

    def test_adaptive_intent_learner_and_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            model_path = os.path.join(tmp, "intent.json")
            learner = AdaptiveIntentLearner(model_path=model_path)
            pred = learner.predict("what is the current time")
            self.assertIsNotNone(pred)
            self.assertEqual(pred["intent_id"], "time")

            # Teach custom alias
            learner.learn("my morning tube", "open_youtube", save_alias=True)
            pred2 = learner.predict("my morning tube")
            self.assertIsNotNone(pred2)
            self.assertEqual(pred2["intent_id"], "open_youtube")
            self.assertTrue(pred2["from_alias"])

    def test_voice_profile_distinguishes_synthetic_speakers(self):
        def synth(f0, f1, f2):
            t = np.arange(32000) / 16000.0
            sig = 0.45 * np.sin(2 * np.pi * f0 * t) + 0.35 * np.sin(2 * np.pi * f1 * t) + 0.20 * np.sin(2 * np.pi * f2 * t)
            return np.clip(sig * 14000.0, -32767, 32767).astype(np.int16)

        with tempfile.TemporaryDirectory() as tmp:
            vp = VoiceProfileManager(profile_path=os.path.join(tmp, "vp.json"))
            ok1, _ = vp.add_sample(synth(125.0, 500.0, 1350.0))
            ok2, _ = vp.add_sample(synth(128.0, 515.0, 1370.0))
            self.assertTrue(ok1 and ok2)

            acc_same, score_same, _, _ = vp.verify(synth(126.0, 508.0, 1360.0), threshold=0.72)
            acc_diff, score_diff, _, _ = vp.verify(synth(260.0, 860.0, 2400.0), threshold=0.72)
            self.assertTrue(acc_same)
            self.assertFalse(acc_diff)
            self.assertGreater(score_same, score_diff + 0.2)

    def test_command_router_extracts_searches_and_preserves_basics(self):
        with tempfile.TemporaryDirectory() as tmp:
            learner = AdaptiveIntentLearner(model_path=os.path.join(tmp, "intent.json"))
            idx = PcResourceIndex()
            idx._indexed = True
            idx.apps = []
            idx.folders = []
            router = WindowsCommandRouter(learner=learner, pc_index=idx)

            res_time = router.execute("what time is it")
            self.assertTrue(res_time["ok"])
            self.assertEqual(res_time["intent_id"], "time")

            res_date = router.execute("what's today's date")
            self.assertTrue(res_date["ok"])
            self.assertEqual(res_date["intent_id"], "date")

            self.assertEqual(router._extract_youtube_search("in youtube search lofi chill"), "lofi chill")
            self.assertEqual(router._extract_google_search("google internship 2027"), "internship 2027")

    def test_memory_store_and_hinglish_confirmation_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "mem.db")
            mem = MemoryStore(db_path=db_path)
            learner = AdaptiveIntentLearner(model_path=os.path.join(tmp, "intent.json"))
            idx = PcResourceIndex()
            idx._indexed = True
            idx.apps = []
            idx.folders = []
            router = WindowsCommandRouter(learner=learner, pc_index=idx, memory=mem)

            # Remember & recall
            r1 = router.execute("remember that my exam is Monday")
            self.assertTrue(r1["ok"])
            r2 = router.execute("what do you remember about exam")
            self.assertIn("Monday", r2["reply"])

            # Forget requires explicit confirmation
            r3 = router.execute("forget my exam")
            self.assertIn("Confirm", r3["reply"])
            self.assertIsNotNone(router.pending_confirmation)
            r4 = router.execute("no")
            self.assertEqual(r4["reply"], "Cancelled.")
            self.assertEqual(len(mem.search_memories("exam")), 1)

            # Hinglish normalization & time
            r_time = router.execute("kya time hua hai")
            self.assertTrue(r_time["ok"])
            self.assertEqual(r_time["intent_id"], "time")

            # Verify allowlist integrity
            self.assertIn("OPEN_APP", ALLOWLISTED_INTENTS)
            self.assertNotIn("EXEC_SHELL", ALLOWLISTED_INTENTS)
            self.assertIsInstance(FasterWhisperAdapter("base"), FasterWhisperAdapter)
            self.assertIsInstance(PiperTtsAdapter(), PiperTtsAdapter)
            self.assertIsInstance(OllamaLocalBrain(), OllamaLocalBrain)

    def test_close_never_opens_app(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            learner = AdaptiveIntentLearner(model_path=os.path.join(tmp, "intent.json"))
            idx = PcResourceIndex()
            idx._indexed = True
            idx.apps = [{"label": "Outlook", "norm": "outlook", "kind": "app", "path": "olk.exe"}]
            idx.folders = []
            launched = []
            idx.launch_app = lambda item: launched.append(item["label"]) or True
            router = WindowsCommandRouter(learner=learner, pc_index=idx)

            with patch("commands_win._close_tab_or_window_by_name", return_value=(False, "I didn't see outlook open.")), \
                 patch("commands_win.subprocess.run") as mock_run:
                mock_run.return_value.returncode = 1
                for phrase in ("close outlook", "hey close outlook", "please close outlook app", "exit outlook", "Close Outlook."):
                    res = router.execute(phrase)
                    self.assertNotIn(res["intent_id"], ("open_pc_app", "open_email"), f"Unexpected open for {phrase}: {res}")
                    self.assertNotIn("Opening", res["reply"], f"Unexpected reply for {phrase}: {res}")
                    self.assertEqual(launched, [], f"launch_app should not be called for {phrase}")

    def test_ollama_optional_and_graceful_fallback(self):
        from unittest.mock import patch
        import requests

        with tempfile.TemporaryDirectory() as tmp:
            learner = AdaptiveIntentLearner(model_path=os.path.join(tmp, "intent.json"))
            idx = PcResourceIndex()
            idx._indexed = True
            idx.apps = []
            idx.folders = []
            brain = OllamaLocalBrain(model="llama3.2:latest")

            # Simulate Ollama completely offline
            with patch("local_brain.requests.get", side_effect=requests.ConnectionError("Connection refused")):
                status = brain.test_connection()
                self.assertFalse(status["reachable"])
                self.assertFalse(status["available"])
                self.assertFalse(brain.is_available())

                router = WindowsCommandRouter(
                    learner=learner,
                    pc_index=idx,
                    brain=brain,
                    get_cfg=lambda: {"ollama_enabled": True},
                )
                # Core commands still work without Ollama
                res_time = router.execute("what time is it")
                self.assertTrue(res_time["ok"])
                self.assertEqual(res_time["intent_id"], "time")

                # Unknown query degrades gracefully without crashing
                res_unk = router.execute("explain quantum entanglement in detail")
                self.assertFalse(res_unk["ok"])
                self.assertEqual(res_unk["intent_id"], "unknown")

            # Simulate Ollama running but with no models installed
            with patch("local_brain.requests.get") as mock_get:
                mock_get.return_value.status_code = 200
                mock_get.return_value.json.return_value = {"models": []}
                status = brain.test_connection()
                self.assertTrue(status["reachable"])
                self.assertFalse(status["available"])
                self.assertFalse(status["selected_model_installed"])

            # Simulate Ollama disabled via config even if brain is passed
            router_disabled = WindowsCommandRouter(
                learner=learner,
                pc_index=idx,
                brain=brain,
                get_cfg=lambda: {"ollama_enabled": False},
            )
            with patch.object(brain, "plan_intent") as mock_plan:
                res_disabled = router_disabled.execute("tell me a random story")
                mock_plan.assert_not_called()
                self.assertEqual(res_disabled["intent_id"], "unknown")

    def test_whisper_config_and_vosk_fallback(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            adapter = FasterWhisperAdapter(model_size="medium", language="hi", beam_size=4, download_root=tmp)
            self.assertEqual(adapter.model_size, "medium")
            self.assertEqual(adapter.language, "hi")
            self.assertFalse(adapter.is_model_cached())
            adapter.set_model_size("invalid_size")
            self.assertEqual(adapter.model_size, "tiny")

            cfg = dict(DEFAULT_CONFIG)
            cfg["stt_engine"] = "whisper"
            engine = WindowsAudioEngine(cfg=cfg)
            pcm = np.ones(16000, dtype=np.int16) * 500
            with patch.object(engine.whisper, "speech_to_text", return_value={"ok": False, "text": "", "error": "model missing"}), \
                 patch.object(engine, "_transcribe_with_vosk", return_value="hello world"):
                res = engine.transcribe_pcm(pcm)
                self.assertTrue(res["ok"])
                self.assertEqual(res["engine"], "vosk")
                self.assertEqual(res["text"], "hello world")

    def test_audio_engine_dictation_isolation(self):
        cfg = dict(DEFAULT_CONFIG)
        clap_hits = []
        engine = WindowsAudioEngine(cfg=cfg, on_double_clap=lambda: clap_hits.append(1))
        engine.start_dictation_capture()
        self.assertTrue(engine.is_dictating())
        engine.start_command_capture()
        self.assertFalse(engine._capture_command)
        engine._handle_double_clap()
        self.assertEqual(clap_hits, [])
        pcm = engine.stop_dictation_capture()
        self.assertFalse(engine.is_dictating())
        self.assertEqual(len(pcm), 0)

    def test_diagnostics_report_without_ollama(self):
        cfg = dict(DEFAULT_CONFIG)
        cfg["ollama_enabled"] = False
        diag = run_diagnostics(cfg, whisper_adapter=FasterWhisperAdapter(), local_brain=OllamaLocalBrain())
        self.assertIn("required", diag)
        self.assertIn("optional", diag)
        report = format_diagnostics_report(diag)
        self.assertIn("Available:", report)
        self.assertIn("Ollama (optional): Disabled in settings", report)

    def test_vocabulary_and_transcript_processor(self):
        with tempfile.TemporaryDirectory() as tmp:
            vocab = VocabularyManager(path=os.path.join(tmp, "vocab.json"))
            self.assertTrue(vocab.add_term("TypeRacer", spoken_forms=["type racer"]))
            self.assertTrue(vocab.update_term("TypeRacer", "TypeRacer", spoken_forms=["type racer", "typeracer"]))
            self.assertIn("TypeRacer", vocab.build_whisper_prompt())

            raw = "um i am testing type racer comma and the the faster whisper period"
            exact = process_transcript(raw, mode="exact", spoken_punctuation=True, vocabulary=vocab)
            self.assertIn("TypeRacer,", exact)
            self.assertIn("Faster-Whisper.", exact)
            self.assertIn("the the", exact)

            clean = process_transcript(
                raw,
                mode="clean",
                spoken_punctuation=True,
                remove_fillers=True,
                vocabulary=vocab,
            )
            self.assertEqual(clean, "I am testing TypeRacer, and the Faster-Whisper.")

            txt_out = os.path.join(tmp, "export.txt")
            vocab.export_file(txt_out)
            vocab2 = VocabularyManager(path=os.path.join(tmp, "vocab2.json"))
            added = vocab2.import_file(txt_out)
            self.assertGreaterEqual(added, 1)
            self.assertTrue(vocab.delete_term("TypeRacer"))

    def test_text_inserter_clipboard_preservation_and_focus_safety(self):
        class FakeBackend:
            def __init__(self, initial="user-clipboard", fail_paste=False):
                self.clip = initial
                self.fail_paste = fail_paste
                self.pasted = []
                self.typed = []

            def get_text(self):
                return True, self.clip

            def set_text(self, t):
                self.clip = t
                return True

            def clear(self):
                self.clip = None
                return True

            def send_ctrl_v(self):
                if self.fail_paste:
                    return False
                self.pasted.append(self.clip)
                return True

            def send_unicode_text(self, t, delay_s=0.0):
                self.typed.append(t)
                return True

        # 1. Normal clipboard insertion restores original clipboard
        backend = FakeBackend(initial="keep-me")
        inserter = TextInserter(backend=backend, get_fg_hwnd=lambda: 101)
        res = inserter.insert_text("Hello world", target_hwnd=101, restore_delay_s=0.0)
        self.assertTrue(res["ok"])
        self.assertEqual(backend.pasted, ["Hello world"])
        self.assertEqual(backend.clip, "keep-me")

        # 2. Clipboard restored even when paste fails
        fail_backend = FakeBackend(initial="keep-on-error", fail_paste=True)
        fail_inserter = TextInserter(backend=fail_backend, get_fg_hwnd=lambda: 101)
        res_fail = fail_inserter.insert_text("Dictated", target_hwnd=101, restore_delay_s=0.0)
        self.assertFalse(res_fail["ok"])
        self.assertEqual(fail_backend.clip, "keep-on-error")

        # 3. Focus change aborts safely
        res_focus = inserter.insert_text("Wrong window", target_hwnd=101, restore_delay_s=0.0)
        self.assertTrue(res_focus["ok"])
        res_changed = TextInserter(backend=backend, get_fg_hwnd=lambda: 202).insert_text(
            "Wrong window", target_hwnd=101, abort_on_focus_change=True, restore_delay_s=0.0
        )
        self.assertFalse(res_changed["ok"])
        self.assertIn("changed", res_changed["error"].lower())

        # 4. Typewriter mode
        res_tw = inserter.insert_text("Unicode ✓", target_hwnd=101, method="typewriter")
        self.assertTrue(res_tw["ok"])
        self.assertEqual(backend.typed, ["Unicode ✓"])

    def test_dictation_never_executes_commands_and_transitions(self):
        from unittest.mock import patch

        cfg = dict(DEFAULT_CONFIG)
        cfg["dictation_cleanup_mode"] = "clean"
        engine = WindowsAudioEngine(cfg=cfg)
        states = []
        inserted = []

        class FakeInserter:
            def insert_text(self, text, **kwargs):
                inserted.append(text)
                return {"ok": True}

        with tempfile.TemporaryDirectory() as tmp:
            vocab = VocabularyManager(path=os.path.join(tmp, "v.json"))
            ctrl = DictationController(
                get_cfg=lambda: cfg,
                audio_engine=engine,
                vocabulary=vocab,
                inserter=FakeInserter(),
                on_state_change=lambda info: states.append(info["state"]),
                get_fg_hwnd=lambda: 555,
            )

            # Simulate running audio engine + spoken command text during dictation
            with patch.object(engine, "is_running", return_value=True), \
                 patch.object(engine, "stop_dictation_capture", return_value=np.ones(16000, dtype=np.int16) * 400), \
                 patch.object(engine, "transcribe_pcm", return_value={"ok": True, "text": "open chrome and search for something", "engine": "whisper"}), \
                 patch("commands_win.webbrowser.open") as mock_browser:
                self.assertTrue(ctrl.start(mode="hold", target_hwnd=555))
                self.assertTrue(ctrl.is_listening())
                res = ctrl.stop_and_insert(async_worker=False)
                self.assertTrue(res["ok"])
                mock_browser.assert_not_called()
                self.assertEqual(inserted, ["Open chrome and search for something. "])
                self.assertEqual(states, ["listening", "transcribing", "inserting", "completed"])

    def test_lan_sync_dictate_vs_command_isolation(self):
        import json
        import socket
        from lan_sync import LanSyncServer

        received_cmds = []
        received_dict = []
        cfg = {"lan_sync_enabled": True, "lan_sync_port": 0, "lan_pairing_token": "654321"}
        srv = LanSyncServer(
            get_cfg=lambda: cfg,
            on_command=lambda t: (received_cmds.append(t), {"ok": True, "reply": "cmd"})[1],
            on_dictate=lambda t: (received_dict.append(t), {"ok": True, "reply": "dictated"})[1],
        )

        # Test _handle_client directly via socketpair
        c1, s1 = socket.socketpair()
        c1.sendall((json.dumps({"token": "654321", "type": "dictate", "text": "open chrome"}) + "\n").encode("utf-8"))
        srv._handle_client(s1)
        resp = json.loads(c1.recv(1024).decode("utf-8"))
        c1.close()
        self.assertTrue(resp["ok"])
        self.assertEqual(received_dict, ["open chrome"])
        self.assertEqual(received_cmds, [])

        # Wrong token rejected
        c2, s2 = socket.socketpair()
        c2.sendall((json.dumps({"token": "000000", "type": "dictate", "text": "hi"}) + "\n").encode("utf-8"))
        srv._handle_client(s2)
        resp2 = json.loads(c2.recv(1024).decode("utf-8"))
        c2.close()
        self.assertFalse(resp2["ok"])

    def test_config_persistence_and_dictation_toggle_cancel(self):
        from unittest.mock import patch
        import config as cfg_mod

        with tempfile.TemporaryDirectory() as tmp:
            tmp_cfg_path = os.path.join(tmp, "config.json")
            with patch.object(cfg_mod, "DATA_DIR", tmp), patch.object(cfg_mod, "CONFIG_PATH", tmp_cfg_path):
                c = cfg_mod.load_config()
                self.assertFalse(c["ollama_enabled"])
                self.assertEqual(c["dictation_cleanup_mode"], "clean")
                c["whisper_model"] = "small"
                c["dictation_hotkey_toggle"] = "ctrl+alt+d"
                cfg_mod.save_config(c)

                c2 = cfg_mod.load_config()
                self.assertEqual(c2["whisper_model"], "small")
                self.assertEqual(c2["dictation_hotkey_toggle"], "ctrl+alt+d")

        cfg = dict(DEFAULT_CONFIG)
        engine = WindowsAudioEngine(cfg=cfg)
        ctrl = DictationController(get_cfg=lambda: cfg, audio_engine=engine, get_fg_hwnd=lambda: 123)
        with patch.object(engine, "is_running", return_value=True), \
             patch.object(engine, "stop_dictation_capture", return_value=np.array([], dtype=np.int16)):
            ctrl.toggle(target_hwnd=123)
            self.assertTrue(ctrl.is_listening())
            ctrl.cancel()
            self.assertEqual(ctrl.state, "idle")


if __name__ == "__main__":
    unittest.main()
