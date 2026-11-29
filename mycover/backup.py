"""データの自動バックアップ（2026-11-29 作者の指示：まずデータが消えないように）。

バックアップ先（config.json の backup.dir。空なら「ユーザーのフォルダ\\MyCover_backup」）：
  db\\mycover_20261203_1030.db … 記録（SQLite）のその時点の写し。新しいものから keep 個を残す
  images\\                     … ジャケット画像（増えた分だけ足す。消さない）
  cards\\                      … カードの一覧・QR（data\\cards の写し）
  runtime.json                 … 予備モードなどの設定
  last_backup.txt              … 最後にバックアップした日時

プロジェクトのフォルダの外に置くので、ZIP でコードを入れ替えたり、フォルダを消したりしても残る。
USB メモリに取りたいときは backup.dir に "E:\\\\MyCover_backup" のように書く。
API キー（config/secrets.json）はバックアップしない。
"""
import logging
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR

log = logging.getLogger("mycover")


class Backup:
    def __init__(self, cfg, db, lock):
        b = cfg.get("backup", {})
        self.dir = Path(b.get("dir") or (Path.home() / "MyCover_backup"))
        self.interval = max(1, int(b.get("interval_min", 10))) * 60
        self.keep = max(1, int(b.get("keep_db", 48)))
        self.db = db
        self.lock = lock
        self.auto = True
        self.last_at = None
        self.last_error = None
        self.running = False
        self._wake = threading.Event()
        self._run_lock = threading.Lock()

    # ------------------------------------------------------------ 実行
    def run(self):
        """今すぐバックアップする。成功したら日時の文字列、失敗したら例外。"""
        with self._run_lock:
            self.running = True
            try:
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                (self.dir / "db").mkdir(parents=True, exist_ok=True)
                # 記録：SQLite の機能で、書き込み中でも壊れない写しを作る
                dest = self.dir / "db" / f"mycover_{stamp}.db"
                with self.lock:
                    out = sqlite3.connect(str(dest))
                    try:
                        self.db.conn.backup(out)
                    finally:
                        out.close()
                olds = sorted((self.dir / "db").glob("mycover_*.db"))
                for p in olds[:-self.keep]:
                    p.unlink()
                # 画像・カード：増えた・変わったファイルだけ写す（消さない）
                self._mirror(DATA_DIR / "images", self.dir / "images")
                self._mirror(DATA_DIR / "cards", self.dir / "cards")
                runtime = DATA_DIR / "runtime.json"
                if runtime.exists():
                    shutil.copy2(runtime, self.dir / "runtime.json")
                self.last_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                (self.dir / "last_backup.txt").write_text(self.last_at + "\n", encoding="utf-8")
                self.last_error = None
                log.info("バックアップしました → %s", self.dir)
                return self.last_at
            except Exception as e:
                self.last_error = str(e)
                log.warning("バックアップに失敗しました：%s", e)
                raise
            finally:
                self.running = False

    @staticmethod
    def _mirror(src: Path, dst: Path):
        if not src.exists():
            return
        for f in src.rglob("*"):
            if not f.is_file():
                continue
            t = dst / f.relative_to(src)
            if t.exists() and t.stat().st_size == f.stat().st_size and t.stat().st_mtime >= f.stat().st_mtime:
                continue
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)

    # ------------------------------------------------------------ 自動
    def start(self):
        try:
            self.last_at = (self.dir / "last_backup.txt").read_text(encoding="utf-8").strip() or None
        except OSError:
            pass
        threading.Thread(target=self._loop, daemon=True).start()

    def kick(self):
        """ジャケットが確定したときなど：少し後にバックアップする（自動がオンのとき）。"""
        self._wake.set()

    def _loop(self):
        time.sleep(5)  # 起動直後に一度
        while True:
            if self.auto:
                try:
                    self.run()
                except Exception:  # noqa: BLE001 - 次の周期でやり直す
                    pass
            self._wake.clear()
            self._wake.wait(self.interval)
            time.sleep(3)  # 確定の直後は、画像の保存が終わるのを少し待つ

    def status(self):
        return {"auto": self.auto, "dir": str(self.dir), "last_at": self.last_at, "last_error": self.last_error,
                "running": self.running, "interval_min": self.interval // 60}
