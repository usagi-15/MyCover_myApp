"""ローカル SQLite（data/mycover.db）。確定済みジャケットと研究用の記録を保存する。

実装指示書 7章：
- covers         ：jacket_no、確定日時、入力文（確定版）、作り直し回数、持ち帰り方法、card_no、token、予備モードか
- cover_attempts ：各回の入力文と生成時間（確定したジャケットのぶんだけ。中止した回は残さない）
- sessions       ：開始・中止・確定の日時（中止した回は入力文を残さず、事実と時間だけ）
- gallery_plays / gallery_events：ギャラリーで再生されたジャケットと、再生位置・お気に入りポイントの操作
個人を特定する情報（IP アドレスなど）は記録しない。

呼び出し側（Exhibit）のロックの中で使う前提。
"""
import sqlite3
from datetime import datetime

from .config import DATA_DIR

DB_PATH = DATA_DIR / "mycover.db"

SCHEMA = """
create table if not exists covers (
  jacket_no     integer primary key,
  session_id    text    not null,
  confirmed_at  text    not null,            -- ISO 8601（展示PCのローカル時刻）
  image_file    text    not null,            -- data/images/ のファイル名
  prompt        text    not null,            -- 確定版の入力文
  remake_count  integer not null,            -- 作り直し回数（生成回数 - 1）
  favorite_sec  real,                         -- お気に入りポイント（秒）。持ち帰り画面の再生バーを右クリックして設定（未設定は null）
  takeaway      text check (takeaway in ('get_it_now', 'take_it_home')),
  card_no       integer unique,
  token         text    not null unique,
  backup_mode   integer not null default 0,  -- 予備モードで作ったか（フェーズ5）
  hidden        integer not null default 0,  -- ギャラリーから非表示（/admin、フェーズ5）
  synced        integer not null default 0   -- Supabase に送信済みか（フェーズ4）
);

create table if not exists cover_attempts (
  jacket_no   integer not null references covers (jacket_no),
  attempt_no  integer not null,               -- 1 から
  prompt      text    not null,
  gen_sec     real,
  created_at  text    not null,
  primary key (jacket_no, attempt_no)
);

create table if not exists sessions (
  id          text primary key,
  started_at  text not null,
  ended_at    text,
  outcome     text check (outcome in ('confirmed', 'aborted')),  -- null：途中（サーバー停止など）
  jacket_no   integer,                         -- 確定したときだけ
  generations integer,                         -- 確定したときだけ：成功した生成の回数
  rejections  integer,                         -- 確定したときだけ：書き直しをお願いした回数
  failures    integer                          -- 確定したときだけ：生成に失敗した回数
);

create table if not exists gallery_plays (
  id          integer primary key autoincrement,
  jacket_no   integer not null,
  started_at  text    not null,
  ended_at    text
);

-- カードの番号合わせ（/admin で直したときの記録。研究データの説明にも使う）
create table if not exists card_fixes (
  id          integer primary key autoincrement,
  at          text    not null,
  kind        text    not null,                -- relink（ジャケットとカードのひも付けを直した）/ next（次に配る番号を変えた）
  jacket_no   integer,
  old_card_no integer,
  new_card_no integer,
  other_jacket_no integer                      -- 入れ替えになった相手のジャケット
);

-- ひも付けを外したカード（Supabase の cards.jacket_no を空にする。送ったら synced = 1）
create table if not exists card_unlinks (
  card_no     integer primary key,
  synced      integer not null default 0
);

create table if not exists gallery_events (
  id          integer primary key autoincrement,
  play_id     integer not null references gallery_plays (id),
  at          text    not null,
  action      text    not null,                -- select / play / pause / seek / skip / from_start / from_favorite / ended / back
  position    real                             -- 操作した時点（seek は移動先）の再生位置（秒）
);
"""


# 後から足した列（既存の data/mycover.db にも追加する）
MIGRATIONS = [
    ("covers", "takeaway_at", "text"),              # 持ち帰り方法を選んだ日時
    ("covers", "card_synced", "integer not null default 0"),  # カードのひも付けを Supabase に送ったか
    ("covers", "remote_image_url", "text"),         # Supabase Storage の公開URL
    ("sessions", "abort_reason", "text"),           # 中止の理由：home（D8で中止）/ timeout（無操作）/ admin（/admin でリセット）
]


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def iso_to_epoch(text):
    return datetime.fromisoformat(text).timestamp()


class Database:
    def __init__(self, path=DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("pragma journal_mode = wal")
        self.conn.execute("pragma foreign_keys = on")
        self.conn.executescript(SCHEMA)
        for table, column, decl in MIGRATIONS:
            cols = {r[1] for r in self.conn.execute(f"pragma table_info({table})")}
            if column not in cols:
                self.conn.execute(f"alter table {table} add column {column} {decl}")

    # ------------------------------------------------------------ 読み込み
    def load_covers(self):
        rows = self.conn.execute("select * from covers order by jacket_no").fetchall()
        return [dict(r) for r in rows]

    def max_jacket_no(self):
        return self.conn.execute("select coalesce(max(jacket_no), 0) from covers").fetchone()[0]

    def max_card_no(self):
        return self.conn.execute("select max(card_no) from covers").fetchone()[0]

    # ------------------------------------------------------------ sessions
    def session_started(self, session_id):
        self.conn.execute("insert into sessions (id, started_at) values (?, ?)", (session_id, now_iso()))

    def session_aborted(self, session_id, reason=None):
        # 中止：入力文や回数は残さず、「中止された」事実・時間・理由だけ
        self.conn.execute("update sessions set ended_at = ?, outcome = 'aborted', abort_reason = ? where id = ?",
                          (now_iso(), reason, session_id))

    # ------------------------------------------------------------ 確定
    def confirm_cover(self, cover, session):
        """確定：covers・cover_attempts・sessions をまとめて書く。"""
        attempts = session["attempts"]
        with self.conn:
            self.conn.execute("begin")
            self.conn.execute(
                """insert into covers (jacket_no, session_id, confirmed_at, image_file, prompt, remake_count,
                                       favorite_sec, token, backup_mode)
                   values (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cover["jacket_no"], session["id"], cover["confirmed_iso"], cover["image"], cover["input"],
                 len(attempts) - 1, cover["favorite_sec"], cover["token"], int(cover.get("backup_mode", 0))))
            self.conn.executemany(
                "insert into cover_attempts (jacket_no, attempt_no, prompt, gen_sec, created_at) values (?, ?, ?, ?, ?)",
                [(cover["jacket_no"], i + 1, a["input"], round(a["gen_sec"], 2), a["created_at"]) for i, a in enumerate(attempts)])
            self.conn.execute(
                """update sessions set ended_at = ?, outcome = 'confirmed', jacket_no = ?,
                                       generations = ?, rejections = ?, failures = ?
                   where id = ?""",
                (cover["confirmed_iso"], cover["jacket_no"], len(attempts),
                 session.get("rejections", 0), session.get("failures", 0), session["id"]))

    def set_favorite(self, jacket_no, sec):
        self.conn.execute("update covers set favorite_sec = ? where jacket_no = ?", (sec, jacket_no))

    # ------------------------------------------------------------ カードの番号合わせ（/admin）
    def set_card(self, jacket_no, card_no):
        """ジャケットのカード番号を変える（None で外す）。Supabase に送り直す印も付ける。"""
        if card_no is None:
            self.conn.execute("update covers set card_no = null, card_synced = 1 where jacket_no = ?", (jacket_no,))
        else:
            self.conn.execute("update covers set card_no = ?, takeaway = 'take_it_home', card_synced = 0, "
                              "takeaway_at = coalesce(takeaway_at, ?) where jacket_no = ?",
                              (card_no, now_iso(), jacket_no))
            self.conn.execute("delete from card_unlinks where card_no = ?", (card_no,))

    def add_unlink(self, card_no):
        self.conn.execute("insert or replace into card_unlinks (card_no, synced) values (?, 0)", (card_no,))

    def unsynced_unlinks(self):
        return [r[0] for r in self.conn.execute("select card_no from card_unlinks where synced = 0 order by card_no")]

    def mark_unlink_synced(self, card_no):
        self.conn.execute("update card_unlinks set synced = 1 where card_no = ?", (card_no,))

    def log_card_fix(self, kind, jacket_no=None, old=None, new=None, other=None):
        self.conn.execute("insert into card_fixes (at, kind, jacket_no, old_card_no, new_card_no, other_jacket_no) "
                          "values (?, ?, ?, ?, ?, ?)", (now_iso(), kind, jacket_no, old, new, other))

    def set_takeaway(self, jacket_no, takeaway, card_no=None):
        self.conn.execute("update covers set takeaway = ?, card_no = ?, takeaway_at = ? where jacket_no = ?",
                          (takeaway, card_no, now_iso(), jacket_no))

    # ------------------------------------------------------------ Supabase 送信（フェーズ4）
    def unsynced_covers(self):
        return [dict(r) for r in self.conn.execute(
            "select * from covers where synced = 0 order by jacket_no").fetchall()]

    def unsynced_card_links(self):
        # ジャケットを送信済みのものだけ（cards.jacket_no は covers を参照するため）
        return [dict(r) for r in self.conn.execute(
            """select jacket_no, card_no, coalesce(takeaway_at, confirmed_at) as confirmed_at from covers
               where card_no is not null and card_synced = 0 and synced = 1 order by jacket_no""").fetchall()]

    def mark_cover_synced(self, jacket_no, url):
        self.conn.execute("update covers set synced = 1, remote_image_url = ? where jacket_no = ?", (url, jacket_no))

    def mark_card_synced(self, jacket_no):
        self.conn.execute("update covers set card_synced = 1 where jacket_no = ?", (jacket_no,))

    def sync_status(self):
        r = self.conn.execute(
            """select count(*) filter (where synced = 0),
                      count(*) filter (where card_no is not null and card_synced = 0) from covers""").fetchone()
        return {"covers_pending": r[0], "cards_pending": r[1]}

    def set_hidden(self, jacket_no, hidden):
        # synced を戻して、Supabase の covers.hidden も送り直す
        self.conn.execute("update covers set hidden = ?, synced = 0 where jacket_no = ?", (int(hidden), jacket_no))

    def today_stats(self):
        today = datetime.now().astimezone().date().isoformat()
        r = self.conn.execute(
            """select count(*),
                      count(*) filter (where outcome = 'confirmed'),
                      count(*) filter (where outcome = 'aborted')
               from sessions where substr(started_at, 1, 10) = ?""", (today,)).fetchone()
        t = self.conn.execute(
            """select count(*) filter (where takeaway = 'get_it_now'),
                      count(*) filter (where takeaway = 'take_it_home'),
                      count(*) filter (where backup_mode = 1)
               from covers where substr(confirmed_at, 1, 10) = ?""", (today,)).fetchone()
        plays = self.conn.execute("select count(*) from gallery_plays where substr(started_at, 1, 10) = ?",
                                  (today,)).fetchone()[0]
        return {"date": today, "sessions": r[0], "confirmed": r[1], "aborted": r[2],
                "get_it_now": t[0], "take_it_home": t[1], "backup": t[2], "gallery_plays": plays}

    # ------------------------------------------------------------ ギャラリー
    def gallery_play_started(self, jacket_no):
        cur = self.conn.execute("insert into gallery_plays (jacket_no, started_at) values (?, ?)",
                                (jacket_no, now_iso()))
        return cur.lastrowid

    def gallery_play_ended(self, play_id):
        self.conn.execute("update gallery_plays set ended_at = ? where id = ? and ended_at is null",
                          (now_iso(), play_id))

    def gallery_event(self, play_id, action, position):
        self.conn.execute("insert into gallery_events (play_id, at, action, position) values (?, ?, ?, ?)",
                          (play_id, now_iso(), action, None if position is None else round(float(position), 2)))

    # ------------------------------------------------------------ 書き出し
    TABLES = ("covers", "cover_attempts", "sessions", "gallery_plays", "gallery_events")

    def rows(self, table):
        if table not in self.TABLES:
            raise ValueError(table)
        cur = self.conn.execute(f"select * from {table}")
        return [d[0] for d in cur.description], cur.fetchall()
