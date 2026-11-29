"""展示の状態を一元管理する（/desk と /display はポーリングでこの状態を取得する）。

確定済みジャケットと研究用の記録は SQLite（mycover/db.py）に保存し、起動時に読み込む。
"""
import json
import logging
import secrets
import threading
import time
import uuid

from . import generator
from .db import Database, iso_to_epoch, now_iso
from .backup import Backup
from .supabase import SyncWorker

# 体験途中（未確定）の画面。ここで HOME を押すと中止確認（D8）を出す
MAKING_SCREENS = {"D3", "D4", "D5"}
log = logging.getLogger("mycover")


class ActionError(Exception):
    pass


class Exhibit:
    def __init__(self, cfg, db=None):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.db = db or Database()
        self.covers = [self._cover_from_row(r) for r in self.db.load_covers()]  # 新しいものが末尾
        self.covers_rev = 0
        self.next_jacket_no = self.db.max_jacket_no() + 1
        last_card = self.db.max_card_no()
        self.next_card_no = cfg["numbering"]["card_start_no"] if last_card is None else last_card + 1
        self.gen_times = []       # 直近の生成時間（秒）
        self.gallery_play_id = None
        runtime = self._load_runtime()
        self.backup_mode = runtime.get("backup_mode", bool(cfg["generation"].get("backup_mode", False)))
        # 管理者用の音の設定（机のメニューの「管理者用」・/admin から）。音量は再起動後も残し、消音は起動時に戻す
        self.sound = {"muted": False, "volume": float(runtime.get("volume", 1.0))}
        # 次に配るカード番号：/admin で合わせた値を再起動後も使う（記録上いちばん大きい番号＋1 より優先）
        if runtime.get("next_card_no"):
            self.next_card_no = int(runtime["next_card_no"])
        self._skip_linked_cards()
        # 自動バックアップ（机の「管理者用」でオン・オフ。初期はオン）
        self.backup = Backup(cfg, self.db, self.lock)
        self.backup.auto = bool(runtime.get("auto_backup", True))
        self._cleanup_images()
        self.sync = SyncWorker(cfg, self.db, self.lock, generator.IMAGES_DIR)
        self._reset_desk()
        self.audio = self._audio_idle()
        self._stop_audio()  # 起動したら待機中のループ再生から始める
        self.display = {"screen": "S1", "cover": None, "mode": None}

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _cover_from_row(r):
        return {
            "jacket_no": r["jacket_no"],
            "image": r["image_file"],
            "image_url": f"/media/images/{r['image_file']}",
            "input": r["prompt"],
            "confirmed_at": iso_to_epoch(r["confirmed_at"]),
            "favorite_sec": r["favorite_sec"],
            "token": r["token"],
            "takeaway": r["takeaway"],
            "card_no": r["card_no"],
            "hidden": bool(r["hidden"]),
        }

    # 予備モードなど、/admin で切り替えて再起動後も残したい値（data/runtime.json）
    RUNTIME_PATH = generator.IMAGES_DIR.parent / "runtime.json"

    def _load_runtime(self):
        try:
            with open(self.RUNTIME_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_runtime(self):
        self.RUNTIME_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(self.RUNTIME_PATH, "w", encoding="utf-8") as f:
            json.dump({"backup_mode": self.backup_mode, "volume": self.sound["volume"],
                       "auto_backup": self.backup.auto if hasattr(self, "backup") else True,
                       "next_card_no": self.next_card_no}, f)

    def _cleanup_images(self):
        """確定済みジャケット以外の画像（前回の途中終了で残ったもの）を消す。"""
        keep = {c["image"] for c in self.covers}
        if generator.IMAGES_DIR.exists():
            for path in generator.IMAGES_DIR.iterdir():
                if path.is_file() and path.name not in keep:
                    path.unlink()

    def _end_gallery_play(self, action=None):
        if self.gallery_play_id is not None:
            if action:
                self.db.gallery_event(self.gallery_play_id, action, self.audio["position"])
            self.db.gallery_play_ended(self.gallery_play_id)
            self.gallery_play_id = None

    def _reset_desk(self):
        self.desk = {"screen": "D1", "modal": None}
        self.session = None
        self.result = None  # 確定後の情報（D6/D7 で使う）

    @staticmethod
    def _audio_idle():
        return {"owner": None, "playing": False, "position": 0.0, "duration": None,
                "seek_seq": 0, "seek_to": 0.0, "range_end": None, "loop": False}

    def _stop_audio(self):
        """体験の音を終える。展示中は操作がない限り曲を流し続けるので、待機中のループ再生に戻す
        （2026-11-29 作者の指示。大型モニターの画面が先頭からループ再生する）。
        seek_seq は単調増加のまま保つ（画面側の取りこぼし防止）。"""
        seq = self.audio["seek_seq"] + 1
        duration = self.audio.get("duration")
        self.audio = self._audio_idle()
        self.audio.update({"owner": "display", "playing": True, "seek_seq": seq, "duration": duration, "loop": True})

    def _set_audio(self, owner, start=0.0, playing=False, range_end=None, loop=False):
        a = self.audio
        a["owner"] = owner
        a["playing"] = playing
        a["position"] = start
        a["seek_to"] = start
        a["seek_seq"] += 1
        a["range_end"] = range_end
        a["loop"] = loop

    def _chorus(self):
        t = self.cfg["track"]
        start = t.get("chorus_start_sec")
        end = t.get("chorus_end_sec")
        if start is None:
            return 0.0, float(t["s2_fallback_seconds"])
        return float(start), (float(end) if end is not None else None)

    def _estimate(self):
        g = self.cfg["generation"]
        recent = self.gen_times[-g["estimate_window"]:]
        est = float(g["initial_estimate_sec"]) if not recent else sum(recent) / len(recent)
        return max(est, float(g["min_pressing_sec"]))

    def _discard_session(self, reason):
        """中止：入力・生成画像・状態を完全に消去する（記録には「中止された」事実・時間・理由だけ残す）。"""
        if self.session:
            self.db.session_aborted(self.session["id"], reason)
            for att in self.session["attempts"]:
                if att.get("image"):
                    generator.delete_image(att["image"])
            self.session["discarded"] = True
        self.session = None

    def _show_s1(self):
        if self.display["mode"] == "gallery":
            self._end_gallery_play()
        self.display = {"screen": "S1", "cover": None, "mode": None}
        if self.audio["owner"] == "display":
            self._stop_audio()

    def _find_cover(self, jacket_no):
        for c in self.covers:
            if c["jacket_no"] == jacket_no and not c.get("hidden"):
                return c
        raise ActionError("cover not found")

    # ------------------------------------------------------------------ 公開
    def snapshot(self):
        with self.lock:
            s = self.session
            session = None
            if s:
                current = s["attempts"][-1] if s["attempts"] else None
                session = {
                    "input": s["input"],
                    "status": s["status"],          # idle / generating / done / error
                    "error": s.get("error"),
                    "notice": s.get("notice"),          # D3 に出す書き直しのお願い
                    "gen_started_at": s.get("gen_started_at"),
                    "estimate_sec": s.get("estimate_sec"),
                    "image_url": f"/media/images/{current['image']}" if current and current.get("image") else None,
                    "image_input": current["input"] if current else None,
                    "attempts": len(s["attempts"]),
                }
            return {
                "now": time.time(),
                "desk": dict(self.desk),
                "session": session,
                "result": self.result,
                "audio": dict(self.audio),
                "display": dict(self.display),
                "covers_rev": self.covers_rev,
                "next_card_no": self.next_card_no,
                "cards_left": self.cards_left(),
                "sound": dict(self.sound),
                "backup": {"auto": self.backup.auto, "last_at": self.backup.last_at, "dir": str(self.backup.dir),
                           "last_error": self.backup.last_error},
            }

    def cards_left(self):
        n = self.cfg["numbering"]
        return max(0, n["card_start_no"] + n["card_count"] - self.next_card_no)

    def public_covers(self):
        with self.lock:
            return [
                {k: c[k] for k in ("jacket_no", "image_url", "input", "confirmed_at", "favorite_sec")}
                for c in reversed(self.covers) if not c.get("hidden")
            ]

    def report(self, client, position, duration, playing, ended):
        """音を鳴らしている画面が再生位置を報告する。"""
        with self.lock:
            a = self.audio
            if a["owner"] != client:
                return
            if position is not None:
                a["position"] = float(position)
            if duration:
                a["duration"] = float(duration)
            if ended:
                a["playing"] = False
                if client == "display" and self.display["mode"] == "confirm":
                    self._show_s1()
                elif client == "display" and self.display["mode"] == "gallery":
                    if self.gallery_play_id is not None:
                        self.db.gallery_event(self.gallery_play_id, "ended", a["position"])
                    a["position"] = 0.0

    def audio_action(self, action, value=None):
        with self.lock:
            a = self.audio
            if a["owner"] is None:
                raise ActionError("no audio owner")
            if action == "play":
                a["playing"] = True
            elif action == "pause":
                a["playing"] = False
            elif action in ("seek", "skip"):
                target = float(value) if action == "seek" else a["position"] + float(value)
                if a["duration"]:
                    target = min(target, a["duration"] - 0.1)
                target = max(0.0, target)
                a["position"] = a["seek_to"] = target
                a["seek_seq"] += 1
            elif action == "from_start":
                a["position"] = a["seek_to"] = 0.0
                a["seek_seq"] += 1
                a["playing"] = True
            elif action == "from_favorite":
                cover = self.display.get("cover")
                fav = cover.get("favorite_sec") if cover else None
                if fav is None:
                    raise ActionError("no favorite point")
                a["position"] = a["seek_to"] = float(fav)
                a["seek_seq"] += 1
                a["playing"] = True
            else:
                raise ActionError(f"unknown audio action: {action}")
            if self.display["mode"] == "gallery" and self.gallery_play_id is not None:
                self.db.gallery_event(self.gallery_play_id, action, a["position"])

    def desk_action(self, action, data):
        with self.lock:
            handler = getattr(self, f"_act_{action}", None)
            if handler is None:
                raise ActionError(f"unknown action: {action}")
            handler(data or {})

    # ------------------------------------------------------------ 画面操作
    def _require(self, *screens):
        if self.desk["screen"] not in screens:
            raise ActionError(f"not allowed on {self.desk['screen']}")

    # メニューは待機中（ホーム・About・Gallery一覧）でのみ開ける。体験の途中では出さない
    IDLE_SCREENS = ("D1", "D2", "D9")

    def _act_menu_open(self, _):
        self._require(*self.IDLE_SCREENS)
        self.desk["modal"] = "menu"

    def _act_menu_close(self, _):
        if self.desk["modal"] == "menu":
            self.desk["modal"] = None

    def _act_start(self, _):
        self._require(*self.IDLE_SCREENS)
        self.session = {"id": uuid.uuid4().hex, "input": "", "attempts": [], "status": "idle",
                        "started_at": time.time(), "favorite_sec": None, "rejections": 0, "failures": 0}
        self.db.session_started(self.session["id"])
        self.desk = {"screen": "D3", "modal": None}
        if self.display["mode"] == "confirm":  # 前の人のサビ再生が残っていれば止める
            self._show_s1()
        # 「聴く・言葉にする」に入ったら、曲を最初から自動で再生する（ループ。2026-11-29 作者の指示）
        self._set_audio("desk", 0.0, playing=True, loop=True)

    def _act_about(self, _):
        self._require(*self.IDLE_SCREENS)
        self.desk = {"screen": "D2", "modal": None}

    def _act_gallery(self, _):
        self._require(*self.IDLE_SCREENS, "D10")
        if self.desk["screen"] == "D10":
            self._end_gallery_play("back")
            self._show_s1()
        self.desk = {"screen": "D9", "modal": None}

    def _act_home(self, _):
        screen = self.desk["screen"]
        if screen in MAKING_SCREENS:
            self.desk["modal"] = "abort"
            return
        if screen == "D10":
            self._end_gallery_play("back")
            self._show_s1()
        if screen in ("D6", "D7a", "D7b"):
            self._finish()
            return
        self._reset_desk()
        if self.audio["owner"] == "desk":
            self._stop_audio()

    def _act_abort_yes(self, _):
        if self.desk["modal"] != "abort":
            raise ActionError("no abort dialog")
        self._discard_session("home")
        self._reset_desk()
        self._stop_audio()

    def _act_abort_no(self, _):
        if self.desk["modal"] == "abort":
            self.desk["modal"] = None

    def _act_generate(self, data):
        self._require("D3", "D5", "D4")
        s = self.session
        text = (data.get("input") if "input" in data else s["input"]) or ""
        text = text.strip()
        if s["status"] == "generating":
            return
        s["input"] = text
        problem = generator.check_input_local(self.cfg, text)
        if problem:
            # 文字数・NGワード：D3 のまま書き直してもらう
            s["notice"] = problem
            if self.desk["screen"] != "D3":
                self.desk = {"screen": "D3", "modal": None}
            raise ActionError(problem)
        s["notice"] = None
        s["status"] = "generating"
        s["error"] = None
        s["gen_started_at"] = time.time()
        s["estimate_sec"] = self._estimate()
        self.desk = {"screen": "D4", "modal": None}
        # 生成が始まったら、サビから流す（そのまま操作がなければループし続ける。2026-11-29 作者の指示）
        self._set_audio("desk", self._chorus()[0], playing=True, loop=True)
        backup = self.backup_mode
        threading.Thread(target=self._run_generation, args=(s, text, backup), daemon=True).start()

    def _run_generation(self, s, text, backup=False):
        try:
            image, sec = generator.generate(self.cfg, text, len(s["attempts"]), backup=backup)
            error = rejected = None
        except generator.InputRejected as e:
            image, sec, error, rejected = None, None, None, str(e)
        except Exception as e:  # noqa: BLE001 - 失敗は画面で再試行を促す
            image, sec, error, rejected = None, None, str(e), None
        if image:
            log.info("生成しました（%.1f 秒）", sec)
            # 「Now Pressing...」を最低限の時間は見せる
            wait = s["gen_started_at"] + float(self.cfg["generation"]["min_pressing_sec"]) - time.time()
            if wait > 0:
                time.sleep(wait)
        elif rejected:
            log.info("入力が受け付けられず、書き直しをお願いしました")
        else:
            log.warning("生成に失敗しました：%s", error)
        with self.lock:
            if s.get("discarded") or self.session is not s:
                if image:
                    generator.delete_image(image)
                return
            if rejected:
                # モデレーション等に引っかかった：D3 に戻して、やさしく書き直しをお願いする
                s["status"] = "done" if s["attempts"] else "idle"
                s["notice"] = rejected
                s["rejections"] = s.get("rejections", 0) + 1
                if self.desk["screen"] == "D4":
                    self.desk = {"screen": "D3", "modal": None}
                return
            if error:
                s["failures"] = s.get("failures", 0) + 1
                s["status"] = "error"
                s["error"] = error
                return
            if not backup:
                self.gen_times.append(sec)
            s["attempts"].append({"input": text, "image": image, "gen_sec": sec, "created_at": now_iso(),
                                  "backup": backup})
            s["status"] = "done"
            if self.desk["screen"] == "D4":
                self.desk["screen"] = "D5"

    def _act_edit(self, _):
        """言葉を変えて作り直す（入力は残す）。"""
        self._require("D5", "D4")
        if self.session["status"] == "generating":
            raise ActionError("生成中です")
        self.session["status"] = "idle" if not self.session["attempts"] else "done"
        self.session["notice"] = None
        self.desk = {"screen": "D3", "modal": None}
        self._set_audio("desk", 0.0, playing=True, loop=True)  # 言葉を考え直すときも最初から

    def _act_retry(self, _):
        """同じ言葉でもう一度試行。"""
        self._require("D5", "D4")
        self._act_generate({})

    def _act_confirm(self, _):
        self._require("D5")
        s = self.session
        if not s["attempts"]:
            raise ActionError("画像がありません")
        last = s["attempts"][-1]
        confirmed_iso = now_iso()
        cover = {
            "jacket_no": self.next_jacket_no,
            "image_url": f"/media/images/{last['image']}",
            "image": last["image"],
            "input": last["input"],
            "confirmed_at": iso_to_epoch(confirmed_iso),
            "confirmed_iso": confirmed_iso,
            "favorite_sec": s.get("favorite_sec"),
            "token": secrets.token_urlsafe(16),
            "takeaway": None,
            "card_no": None,
            "hidden": False,
            "backup_mode": bool(last.get("backup")),  # 予備モードの作例で確定したか（研究データ用）
        }
        self.db.confirm_cover(cover, s)  # 失敗したら例外（画面は D5 のまま）
        # 確定しなかった画像は消す
        for a in s["attempts"][:-1]:
            generator.delete_image(a["image"])
        self.next_jacket_no += 1
        self.covers.append(cover)
        self.covers_rev += 1
        self.session = None
        self.result = {"jacket_no": cover["jacket_no"], "token": cover["token"], "card_no": None,
                       "favorite_sec": None,
                       "mobile_url": self.cfg["mobile"]["base_url"] + "?t=" + cover["token"]}
        self.desk = {"screen": "D6", "modal": None}
        self._play_on_display(cover, mode="confirm")
        self.sync.kick()  # スマホで QR を読む前に Supabase へ送る
        self.backup.kick()

    def _play_on_display(self, cover, mode, start=None):
        public = {k: cover[k] for k in ("jacket_no", "image_url", "input", "favorite_sec")}
        self.display = {"screen": "S2", "cover": public, "mode": mode}
        if mode == "confirm":
            # 持ち帰り（D6・D7）の間はサビからループし、机の再生バーで操作できる。
            # 持ち帰りを終えたら _wind_down_confirm でサビの終わりまで流して S1 に戻る
            self._set_audio("display", self._chorus()[0], playing=True, loop=True)
        else:
            self._set_audio("display", start if start is not None else 0.0, playing=True)

    def _act_get_it_now(self, _):
        self._require("D6")
        self._cover_by_no(self.result["jacket_no"])["takeaway"] = "get_it_now"
        self.db.set_takeaway(self.result["jacket_no"], "get_it_now")
        self.desk["screen"] = "D7a"

    def _act_take_it_home(self, _):
        self._require("D6")
        if self.cards_left() <= 0:
            raise ActionError("カードがありません")
        cover = self._cover_by_no(self.result["jacket_no"])
        cover["takeaway"] = "take_it_home"
        cover["card_no"] = self.next_card_no
        self.db.set_takeaway(cover["jacket_no"], "take_it_home", self.next_card_no)
        self.result["card_no"] = self.next_card_no
        self.next_card_no += 1
        self._skip_linked_cards()
        self._save_runtime()
        self.desk["screen"] = "D7b"
        self.sync.kick()

    def _skip_linked_cards(self):
        """次に配るカード番号が、すでにジャケットとひも付いた番号なら飛ばす。"""
        used = {c["card_no"] for c in self.covers if c.get("card_no") is not None}
        while self.next_card_no in used:
            self.next_card_no += 1

    def _cover_by_no(self, no):
        for c in self.covers:
            if c["jacket_no"] == no:
                return c
        raise ActionError("cover not found")

    def _act_finish(self, _):
        self._require("D6", "D7a", "D7b")
        self._finish()

    def _finish(self):
        # 大型モニターの再生はサビの終わりまで続け、終わったら S1 に戻る
        self._wind_down_confirm()
        self._reset_desk()

    def _wind_down_confirm(self):
        a = self.audio
        if self.display["mode"] != "confirm" or a["owner"] != "display":
            return
        a["loop"] = False
        _, end = self._chorus()
        if end is None:
            a["range_end"] = None  # サビの終わりが未設定：曲の終わりまで
        elif a["position"] < end:
            a["range_end"] = end
        else:
            self._show_s1()

    def _act_set_favorite(self, data):
        """持ち帰り画面の再生バーを右クリックした位置を、このジャケットのお気に入りポイントにする。"""
        self._require("D6", "D7a", "D7b")
        pos = max(0.0, float(data["position"]))
        if self.audio.get("duration"):
            pos = min(pos, float(self.audio["duration"]))
        pos = round(pos, 1)
        cover = self._cover_by_no(self.result["jacket_no"])
        cover["favorite_sec"] = pos
        self.db.set_favorite(cover["jacket_no"], pos)
        self.result["favorite_sec"] = pos
        shown = self.display.get("cover")
        if shown and shown["jacket_no"] == cover["jacket_no"]:
            shown["favorite_sec"] = pos

    def _act_gallery_select(self, data):
        self._require("D9", "D10")
        cover = self._find_cover(int(data["jacket_no"]))
        self._end_gallery_play("back" if self.desk["screen"] == "D10" else None)
        self.desk = {"screen": "D10", "modal": None, "jacket_no": cover["jacket_no"]}
        # お気に入りポイントがあればそこから、なければサビから
        fav = cover.get("favorite_sec")
        self._play_on_display(cover, mode="gallery", start=fav if fav is not None else self._chorus()[0])
        self.gallery_play_id = self.db.gallery_play_started(cover["jacket_no"])
        self.db.gallery_event(self.gallery_play_id, "select", 0.0)

    # ------------------------------------------------------------ 無操作タイムアウト（desk が判定して呼ぶ）
    # D2・D6・D7a・D7b・D9・D10：ホームへ戻す。D3〜D5：「まだ続けますか？」を出す
    TIMEOUT_HOME_SCREENS = ("D2", "D6", "D7a", "D7b", "D9", "D10")

    def _act_idle_timeout(self, _):
        screen = self.desk["screen"]
        if screen in self.TIMEOUT_HOME_SCREENS:
            if screen == "D10":
                self._end_gallery_play("timeout")
                self._show_s1()
            if screen in ("D6", "D7a", "D7b"):
                self._wind_down_confirm()
            self._reset_desk()
            if self.audio["owner"] == "desk":
                self._stop_audio()
        elif screen in MAKING_SCREENS:
            if self.session and self.session["status"] == "generating":
                return  # 生成を待っている間は聞かない
            self.desk["modal"] = "idle"

    def _act_idle_continue(self, _):
        if self.desk["modal"] == "idle":
            self.desk["modal"] = None

    def _act_idle_abort(self, _):
        """「まだ続けますか？」に答えがなかった：中止扱いでホームへ。"""
        if self.desk["modal"] != "idle":
            raise ActionError("no idle dialog")
        self._discard_session("timeout")
        self._reset_desk()
        self._stop_audio()

    # ------------------------------------------------------------ /admin
    def admin_status(self):
        with self.lock:
            stats = self.db.today_stats()
            return {
                "desk_screen": self.desk["screen"],
                "display_screen": self.display["screen"],
                "in_session": self.session is not None,
                "backup_mode": self.backup_mode,
                "sound": dict(self.sound),
                "backup": self.backup.status(),
                "card_links": self.admin_card_links(),
                "card_range": list(self._card_range()),
                "generator_backend": generator.resolve_backend(self.cfg),
                "cards_left": self.cards_left(),
                "next_card_no": self.next_card_no,
                "next_jacket_no": self.next_jacket_no,
                "covers_total": len(self.covers),
                "today": stats,
                "sync": {"enabled": self.sync.client.enabled, **self.db.sync_status(),
                         "last_error": self.sync.last_error},
                "covers": [{"jacket_no": c["jacket_no"], "image_url": c["image_url"], "input": c["input"],
                            "hidden": c.get("hidden", False), "takeaway": c.get("takeaway"),
                            "card_no": c.get("card_no")} for c in reversed(self.covers)],
            }

    def admin_reset(self):
        """画面が止まったときなど：体験を中断（中止扱い）し、机をホーム・大型モニターを S1 に戻す。記録は消さない。"""
        with self.lock:
            if self.session:
                self._discard_session("admin")
            self._end_gallery_play("admin")
            self._reset_desk()
            self.display = {"screen": "S1", "cover": None, "mode": None}
            self._stop_audio()

    # ------------------------------------------------------------ /admin：カードの番号合わせ
    def _card_range(self):
        n = self.cfg["numbering"]
        return n["card_start_no"], n["card_start_no"] + n["card_count"] - 1

    def admin_set_next_card(self, no):
        """次に配るカード番号を、紙のカードの山の一番上の番号に合わせる。"""
        with self.lock:
            no = int(no)
            first, last = self._card_range()
            if not first <= no <= last + 1:
                raise ActionError(f"カード番号は {first}〜{last} です")
            owner = next((c for c in self.covers if c.get("card_no") == no), None)
            if owner:
                raise ActionError(f"No.{no:04d} のカードは、すでにジャケット No.{owner['jacket_no']:04d} とひも付いています")
            old = self.next_card_no
            self.next_card_no = no
            self._save_runtime()
            self.db.log_card_fix("next", old=old, new=no)
            log.info("次に配るカードを No.%s → No.%s に変えました", old, no)

    def admin_relink_card(self, jacket_no, card_no):
        """ジャケットに、来場者が実際に持っていったカードをひも付け直す。
        そのカードが別のジャケットとひも付いていたら、2つのカードを入れ替える。"""
        with self.lock:
            jacket_no, card_no = int(jacket_no), int(card_no)
            first, last = self._card_range()
            if not first <= card_no <= last:
                raise ActionError(f"カード番号は {first}〜{last} です")
            me = self._cover_by_no(jacket_no)
            old = me.get("card_no")
            if old == card_no:
                return
            other = next((c for c in self.covers if c.get("card_no") == card_no), None)
            # 一意の制約に引っかからない順番で書き換える
            self.db.set_card(jacket_no, None)
            if other:
                self.db.set_card(other["jacket_no"], old)  # old が None なら、相手はカードなしになる
                other["card_no"] = old
                if old is None:
                    other["takeaway"] = other.get("takeaway")
            elif old is not None:
                self.db.add_unlink(old)  # 空いたカードは Supabase でもひも付けを外す
            self.db.set_card(jacket_no, card_no)
            me["card_no"] = card_no
            me["takeaway"] = "take_it_home"
            self.db.log_card_fix("relink", jacket_no=jacket_no, old=old, new=card_no,
                                 other=other["jacket_no"] if other else None)
            self._skip_linked_cards()
            self._save_runtime()
            log.info("ジャケット No.%s のカードを No.%s → No.%s にしました%s", jacket_no, old, card_no,
                     f"（No.{other['jacket_no']} と入れ替え）" if other else "")
        self.sync.kick()
        self.backup.kick()

    def admin_card_links(self, limit=15):
        """カードとひも付いたジャケット（新しい順）。番号合わせのときに見る。"""
        rows = [c for c in reversed(self.covers) if c.get("card_no") is not None][:limit]
        return [{"jacket_no": c["jacket_no"], "card_no": c["card_no"], "image_url": c["image_url"]} for c in rows]

    # ------------------------------------------------------------ /admin：バックアップ
    def admin_backup_now(self):
        return self.backup.run()

    def admin_set_auto_backup(self, on):
        with self.lock:
            self.backup.auto = bool(on)
            self._save_runtime()
        if on:
            self.backup.kick()

    def admin_set_sound(self, muted=None, volume=None):
        """音楽を止める（消音）・再開する、音量（0〜1）。机と大型モニターの両方に効く。"""
        with self.lock:
            if muted is not None:
                self.sound["muted"] = bool(muted)
                log.info("音楽：%s", "停止（消音）" if self.sound["muted"] else "再開")
            if volume is not None:
                self.sound["volume"] = round(min(1.0, max(0.0, float(volume))), 2)
                self._save_runtime()

    def admin_set_backup_mode(self, on):
        with self.lock:
            self.backup_mode = bool(on)
            self._save_runtime()
            log.info("予備モード：%s", "オン" if self.backup_mode else "オフ")

    def admin_set_hidden(self, jacket_no, hidden):
        with self.lock:
            cover = self._cover_by_no(int(jacket_no))
            cover["hidden"] = bool(hidden)
            self.db.set_hidden(cover["jacket_no"], bool(hidden))  # Supabase にも送り直す
            self.covers_rev += 1
            if hidden and (self.display.get("cover") or {}).get("jacket_no") == cover["jacket_no"] \
                    and self.display["mode"] == "gallery":
                self._show_s1()
                if self.desk["screen"] == "D10":
                    self.desk = {"screen": "D9", "modal": None}
        self.sync.kick()
