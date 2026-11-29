"""『My Cover』展示アプリ（Flask サーバー）。起動：python app.py"""
import io
import json
import logging

import qrcode
from flask import Flask, abort, jsonify, render_template, request, send_from_directory

from mycover.config import DATA_DIR, ROOT, STATIC_DIR, load_config, load_samples
from mycover.dummy_assets import ensure_dummy_assets
from mycover.generator import resolve_backend
from mycover.state import ActionError, Exhibit

cfg = load_config()
dummy = ensure_dummy_assets()
exhibit = Exhibit(cfg)

app = Flask(__name__)
# CSS・JS を古いまま使わないよう、ブラウザに毎回確かめさせる（新しいコードに入れ替えたとき用）
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.context_processor
def asset_helper():
    """テンプレートの {{ asset('css/desk.css') }}：ファイルの更新時刻を ?v= に付け、変わったら必ず読み直させる。"""
    def asset(path):
        try:
            v = int((STATIC_DIR / path).stat().st_mtime)
        except OSError:
            v = 0
        return f"/static/{path}?v={v}"
    return {"asset": asset}


def code_date():
    """このフォルダのコードの日付（いちばん新しいファイルの更新日時）。ZIP を取り直したか確かめる用。"""
    import datetime
    newest = 0.0
    for sub in ("templates", "static/css", "static/js", "mycover", "config"):
        for f in (ROOT / sub).glob("*"):
            if f.is_file():
                newest = max(newest, f.stat().st_mtime)
    newest = max(newest, (ROOT / "app.py").stat().st_mtime)
    return datetime.datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M")


def client_config():
    """画面側に渡す設定（秘密情報は含めない）。"""
    track = dict(cfg["track"])
    audio_path = STATIC_DIR / track["audio_url"].removeprefix("/static/")
    if not audio_path.exists():
        track["audio_url"] = dummy["audio_url"]
        track["is_dummy_audio"] = True
    samples = [{"image_url": "/static/" + s["image"], "text": s["text"]} for s in load_samples()]
    samples += dummy["samples"][len(samples):]  # 3つに満たない分はダミー作例で埋める
    return {
        "track": track,
        "poll_interval_ms": cfg["poll_interval_ms"],
        "numbering": cfg["numbering"],
        "max_chars": cfg["input"]["max_chars"],
        "highlight_new_sec": cfg["display"]["highlight_new_sec"],
        "timeouts": cfg["timeouts"],
        "release": {k: v for k, v in cfg["release"].items() if not k.startswith("_")},
        "samples": samples,
    }


def lan_ip():
    """このPCの LAN 内の IP アドレス（別の端末から開くときに使う）。実際には通信しない。"""
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            return s.getsockname()[0]
    except OSError:
        return "（PCのIPアドレス）"


@app.route("/")
def index():
    return '<p><a href="/desk">/desk</a>（机のモニター） / <a href="/display">/display</a>（大型モニター）</p>'


@app.route("/desk")
def desk():
    return render_template("desk.html", config_json=json.dumps(client_config(), ensure_ascii=False))


@app.route("/display")
def display():
    return render_template("display.html", config_json=json.dumps(client_config(), ensure_ascii=False))


MOBILE_DIR = ROOT / "mobile"


@app.route("/m/")
@app.route("/m/<path:filename>")
def mobile(filename="index.html"):
    """スマホ用ページ（GitHub Pages に置くものと同じ mobile/）を開発中に PC からも配信する。"""
    if filename == cfg["track"].get("mobile_mp3", "B7F.mp3") and not (MOBILE_DIR / filename).exists():
        return send_from_directory(STATIC_DIR / "audio", filename)
    return send_from_directory(MOBILE_DIR, filename)


@app.route("/media/<path:filename>")
def media(filename):
    return send_from_directory(DATA_DIR, filename)


@app.post("/api/poll")
def api_poll():
    body = request.get_json(silent=True) or {}
    client = body.get("client")
    if client in ("desk", "display") and "position" in body:
        exhibit.report(client, body.get("position"), body.get("duration"),
                       body.get("playing"), body.get("ended", False))
    return jsonify(exhibit.snapshot())


@app.get("/api/version")
def api_version():
    """動いているサーバーのコードの日付とフォルダ（start_exhibit.bat が表示する。古いフォルダのサーバーが残っていないか確かめる用）。"""
    return f"code date: {code_date()} / folder: {ROOT}\n", 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.get("/api/covers")
def api_covers():
    return jsonify(exhibit.public_covers())


@app.post("/api/desk/<action>")
def api_desk(action):
    try:
        exhibit.desk_action(action, request.get_json(silent=True))
    except ActionError as e:
        return jsonify({"ok": False, "error": str(e), "state": exhibit.snapshot()}), 409
    return jsonify({"ok": True, "state": exhibit.snapshot()})


@app.post("/api/audio/<action>")
def api_audio(action):
    body = request.get_json(silent=True) or {}
    try:
        exhibit.audio_action(action, body.get("value"))
    except ActionError as e:
        return jsonify({"ok": False, "error": str(e)}), 409
    return jsonify({"ok": True, "state": exhibit.snapshot()})


# ------------------------------------------------------------ /admin（展示PCの localhost からのみ）
@app.before_request
def admin_localhost_only():
    if request.path.startswith("/admin") and request.remote_addr not in ("127.0.0.1", "::1"):
        abort(403)


@app.get("/admin")
def admin_page():
    return render_template("admin.html")


@app.get("/admin/api/status")
def admin_status():
    return jsonify(exhibit.admin_status())


@app.post("/admin/api/<action>")
def admin_action(action):
    body = request.get_json(silent=True) or {}
    if action == "reset":
        exhibit.admin_reset()
    elif action == "backup":
        exhibit.admin_set_backup_mode(body.get("on"))
    elif action == "backup_now":
        try:
            exhibit.admin_backup_now()
        except Exception as e:  # noqa: BLE001 - 画面に理由を出す
            return jsonify({"ok": False, "error": f"バックアップに失敗しました：{e}", **exhibit.admin_status()}), 500
    elif action == "auto_backup":
        exhibit.admin_set_auto_backup(bool(body.get("on")))
    elif action in ("next_card", "relink"):
        try:
            if action == "next_card":
                exhibit.admin_set_next_card(body["card_no"])
            else:
                exhibit.admin_relink_card(body["jacket_no"], body["card_no"])
        except (KeyError, ValueError, TypeError):
            return jsonify({"ok": False, "error": "番号を正しく入れてください", **exhibit.admin_status()}), 400
        except ActionError as e:
            return jsonify({"ok": False, "error": str(e), **exhibit.admin_status()}), 409
    elif action == "sound":
        try:
            exhibit.admin_set_sound(body.get("muted"), body.get("volume"))
        except (TypeError, ValueError):
            abort(400)
    elif action == "hide":
        try:
            exhibit.admin_set_hidden(body["jacket_no"], body.get("hidden", True))
        except (KeyError, ActionError):
            abort(400)
    else:
        abort(404)
    return jsonify(exhibit.admin_status())


@app.get("/api/qr")
def api_qr():
    data = request.args.get("data", "")
    if not data or len(data) > 500:
        abort(400)
    img = qrcode.make(data, border=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue(), 200, {"Content-Type": "image/png", "Cache-Control": "no-store"}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # 0.5秒ごとのポーリングで窓が埋まらないよう、リクエストごとのログは出さない（エラーは出る）
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    backend = resolve_backend(cfg)
    print(f"[My Cover] コードの日付：{code_date()}（いちばん新しいファイルの日時。新しいコードを入れたのに古いときは、別のフォルダを開いていないか確認）")
    print(f"[My Cover] 画像生成：{backend}"
          + (f"（モデル {cfg['openai']['model']} / 品質 {cfg['openai']['quality']}）" if backend == "openai"
             else "（ダミー。OpenAI を使うには API キーを設定）"))
    exhibit.sync.start()
    exhibit.backup.start()
    print(f"[My Cover] 自動バックアップ：{'オン' if exhibit.backup.auto else 'オフ'}（保存先 {exhibit.backup.dir}）")
    print("[My Cover] クラウド（Supabase）への送信：" + ("有効" if exhibit.sync.client.enabled else "未設定（set_supabase_key.bat で設定）"))
    port = cfg["server"]["port"]
    print(f"[My Cover] このPCで開く：http://127.0.0.1:{port}/desk と http://127.0.0.1:{port}/display")
    if cfg["server"]["host"] == "0.0.0.0":
        print(f"[My Cover] 同じネットワークの別の端末で開く：http://{lan_ip()}:{port}/desk ・ /display ・ /m/")
    print("[My Cover] この窓を閉じるとサーバーが止まります。生成の結果はここに表示されます")
    app.run(host=cfg["server"]["host"], port=cfg["server"]["port"], threaded=True, debug=False)
