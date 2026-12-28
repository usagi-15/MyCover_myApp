"""体験データの集計（会期中の体験と、会期後の再訪）。展示PCで実行する。

使い方（プロジェクトのフォルダで）：
    py tools/stats.py
    py tools/stats.py --start 2026-12-03 --end 2026-12-05 --after "2026-12-05T16:30"   … 会期・会期後の区切りを変える

数えるもの：
  - 会期中（--start〜--end の日付）の体験：data/mycover.db（展示PCの記録）から
  - 会期後（--after 以降）の再訪：Supabase の閲覧記録（page_views・page_events）から。
    会期中に作られたジャケットのページだけを数える（会期前のテストのページは除く）。
    Supabase の秘密キー（set_supabase_key.bat で設定したもの）を使う。つながらないときは、そこだけ「取得できませんでした」と出る。
結果は画面に出し、data/export/stats_<日時>.txt にも保存する。記録は読むだけで、何も変えない。
"""
import argparse
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mycover.config import DATA_DIR, load_config  # noqa: E402
from mycover.db import DB_PATH  # noqa: E402


def local_stats(conn, start, end):
    """会期中の体験（日付は展示PCの記録の日付＝日本時間）。"""
    in_term = "substr({col}, 1, 10) between ? and ?"
    s = conn.execute(
        f"""select count(*),
                   count(*) filter (where outcome = 'confirmed'),
                   count(*) filter (where outcome = 'aborted'),
                   count(*) filter (where outcome is null)
            from sessions where {in_term.format(col='started_at')}""", (start, end)).fetchone()
    reasons = dict(conn.execute(
        f"""select coalesce(abort_reason, '不明'), count(*) from sessions
            where outcome = 'aborted' and {in_term.format(col='started_at')} group by 1""", (start, end)).fetchall())
    c = conn.execute(
        f"""select count(*), avg(remake_count), max(remake_count),
                   count(*) filter (where takeaway = 'get_it_now'),
                   count(*) filter (where takeaway = 'take_it_home'),
                   count(*) filter (where takeaway is null),
                   count(*) filter (where backup_mode = 1),
                   count(*) filter (where favorite_sec is not null)
            from covers where {in_term.format(col='confirmed_at')}""", (start, end)).fetchone()
    covers = conn.execute(
        f"select jacket_no, token, card_no, takeaway from covers where {in_term.format(col='confirmed_at')}",
        (start, end)).fetchall()
    return {"sessions": s[0], "confirmed": s[1], "aborted": s[2], "unfinished": s[3], "abort_reasons": reasons,
            "covers": c[0], "remake_avg": c[1] or 0, "remake_max": c[2] or 0, "get_it_now": c[3],
            "take_it_home": c[4], "no_choice": c[5], "backup": c[6], "favorite": c[7], "cover_rows": covers}


def remote_stats(cfg, covers, after_iso):
    """会期後の再訪（Supabase）。会期中のジャケットのページだけ数える。"""
    from mycover.supabase import Supabase

    client = Supabase(cfg)
    if not client.enabled:
        raise RuntimeError("Supabase の秘密キーが未設定です（set_supabase_key.bat で設定）")
    tokens = {r[1]: r[3] for r in covers}                     # Get It Now のページ（?t=）
    card_nos = {r[2] for r in covers if r[2] is not None}
    cards = client.select("cards", {"select": "card_no,card_token", "limit": "1000"})
    card_tokens = {k["card_token"] for k in cards if k["card_no"] in card_nos}  # カードのページ（?c=）

    def fetch(table, time_col, cols):
        rows, offset = [], 0
        while True:
            page = client.select(table, {"select": cols, time_col: f"gte.{after_iso}",
                                         "order": "id", "offset": str(offset), "limit": "1000"})
            rows += page
            if len(page) < 1000:
                return rows
            offset += 1000

    views = fetch("page_views", "viewed_at", "kind,token,card_token")
    events = fetch("page_events", "created_at", "event,token,card_token")
    mine = lambda r: (r.get("token") in tokens) or (r.get("card_token") in card_tokens)  # noqa: E731
    views = [v for v in views if mine(v)]
    events = [e for e in events if mine(e)]
    out = {"views": len(views)}
    for kind, key in (("get_it_now", "token"), ("card", "card_token")):
        vs = [v for v in views if v["kind"] == kind]
        out[kind] = {"views": len(vs), "people": len({v[key] for v in vs})}
    out["events"] = {}
    for e in events:
        out["events"][e["event"]] = out["events"].get(e["event"], 0) + 1
    return out


def main():
    ap = argparse.ArgumentParser(description="体験データの集計")
    ap.add_argument("--start", default="2026-12-03", help="会期の初日（既定 2026-12-03）")
    ap.add_argument("--end", default="2026-12-05", help="会期の最終日（既定 2026-12-05）")
    ap.add_argument("--after", default="2026-12-05T16:30", help="会期後の始まり（日本時間。既定 2026-12-05T16:30＝最終日の終了）")
    ap.add_argument("--db", default=str(DB_PATH), help="記録のファイル（既定 data/mycover.db。バックアップの db を指定してもよい）")
    args = ap.parse_args()

    db = Path(args.db)
    if not db.exists():
        print(f"記録が見つかりません：{db}")
        return 1
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)  # 読むだけ
    L = local_stats(conn, args.start, args.end)
    after = datetime.fromisoformat(args.after)
    if after.tzinfo is None:
        after = after.replace(tzinfo=datetime.now().astimezone().tzinfo)
    after_iso = after.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    lines = [f"『My Cover』体験データ（会期 {args.start}〜{args.end}、集計 {time.strftime('%Y-%m-%d %H:%M')}）", ""]
    reasons = "、".join(f"{ {'home': 'HOMEで中止', 'timeout': '無操作', 'admin': '管理者がリセット'}.get(k, k) } {v}"
                       for k, v in L["abort_reasons"].items()) or "なし"
    lines += [
        f"体験者数（開始した回数）            {L['sessions']} 回",
        f"確定したジャケット数                {L['covers']} 枚",
        f"途中で中止した回数                  {L['aborted']} 回（内訳：{reasons}）",
        f"1人あたりの作り直し回数（平均）     {L['remake_avg']:.2f} 回（最大 {L['remake_max']} 回）",
        f"Get It Now（スマホ保存）            {L['get_it_now']} 人",
        f"Take It Home（カード）              {L['take_it_home']} 人",
    ]
    try:
        R = remote_stats(load_config(), L["cover_rows"], after_iso)
        g, k = R["get_it_now"], R["card"]
        rate = lambda people, base: f"{people / base * 100:.0f}%" if base else "-"  # noqa: E731
        lines.append(f"会期後の再訪（ページアクセス）      {R['views']} 回"
                     f"（スマホ保存の人 {g['people']}人・{g['views']}回 ／ カードの人 {k['people']}人・{k['views']}回）")
        lines.append(f"  再訪した人の割合                  スマホ保存 {rate(g['people'], L['get_it_now'])}"
                     f" ／ カード {rate(k['people'], L['take_it_home'])}")
        ev = R["events"]
        names = {"official_download": "公式ジャケットのダウンロード", "mv_click": "MVへのクリック",
                 "compare_view": "あなた盤と公式盤の見比べ", "mp3_download": "楽曲のダウンロード"}
        lines.append("  会期後のページ内の操作            " + ("、".join(f"{names.get(n, n)} {ev[n]}回" for n in names if n in ev) or "なし"))
    except Exception as e:  # noqa: BLE001 - ローカルの集計だけでも出す
        lines.append(f"会期後の再訪（ページアクセス）      取得できませんでした（{e}）")
    lines += ["", "参考",
              f"  確定したのに持ち帰り方を選ばなかった  {L['no_choice']} 人",
              f"  予備モードで確定                      {L['backup']} 枚",
              f"  お気に入りポイントを設定              {L['favorite']} 枚",
              f"  途中で終わった体験（サーバー停止など） {L['unfinished']} 回",
              f"  会期後の区切り                        {args.after}（日本時間）以降"]
    text = "\n".join(lines)
    print(text)
    out = DATA_DIR / "export" / f"stats_{time.strftime('%Y%m%d_%H%M%S')}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(f"\n保存しました：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
