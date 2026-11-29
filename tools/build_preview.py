"""desk・display のプレビュー（サーバーなしでブラウザだけで動く版）を作る。

使い方：python tools/build_preview.py <出力フォルダ>
- 画面の HTML・CSS・JS は本物をそのまま使い、/api/* は tools/preview/mock.js がブラウザの中で代わりに答える。
- ジャケット・音はダミー（mycover/dummy_assets.py で作る）。楽曲・API キー・data/ の記録は含めない。
- 展示には使わない。作者が画面の見た目を確かめるためのもの。
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import qrcode  # noqa: E402
from flask import Flask, render_template  # noqa: E402

from mycover.config import STATIC_DIR, load_config  # noqa: E402
from mycover.dummy_assets import _make_tone, make_cover_image  # noqa: E402

SAMPLE_WORDS = [
    "地下鉄のホームに降りていく青い光", "壁の向こうで誰かが息をしている", "夜明け前の東京を横から切った断面",
    "小さな点がいくつも灯っている", "冷たいコンクリートとあたたかい手", "深い場所で鳴っている低い音",
    "ひとりぶんの明かりが揺れる", "地上の喧騒が遠くに聞こえる",
]


def main(out: Path):
    cfg = load_config()
    if out.exists():
        shutil.rmtree(out)
    (out / "media").mkdir(parents=True)

    # ダミーのジャケット（ギャラリー用と、生成したときに出す用）
    covers = []
    for i, word in enumerate(SAMPLE_WORDS):
        name = f"cover_{i + 1}.png"
        make_cover_image(out / "media" / name, word, seed=i + 101, size=512)
        covers.append({"jacket_no": i + 1, "image_url": f"media/{name}", "input": word,
                       "confirmed_at": 1764300000 + i * 60, "favorite_sec": 42.0 if i % 2 else None})
    generated = []
    for i in range(4):
        name = f"gen_{i + 1}.png"
        make_cover_image(out / "media" / name, "（プレビュー）生成されたジャケット", seed=i + 201, size=512)
        generated.append(f"media/{name}")
    samples = []
    for i in range(3):
        name = f"sample_{i + 1}.png"
        make_cover_image(out / "media" / name, f"（ダミー作例 {i + 1}）", seed=i + 10, size=512)
        samples.append({"image_url": f"media/{name}", "text": f"（ダミー作例 {i + 1}）TODO: 作例の入力文"})
    _make_tone(out / "media" / "dummy_track.wav", seconds=60)
    qrcode.make(cfg["mobile"]["base_url"] + "?t=preview", border=2).save(out / "media" / "qr.png")

    # 画面に渡す設定（app.py の client_config と同じ形。音とサンプルはダミー）
    track = {k: v for k, v in cfg["track"].items() if not k.startswith("_")}
    track["audio_url"] = "media/dummy_track.wav"
    track["is_dummy_audio"] = True
    client = {
        "track": track, "poll_interval_ms": cfg["poll_interval_ms"], "numbering": cfg["numbering"],
        "max_chars": cfg["input"]["max_chars"], "highlight_new_sec": cfg["display"]["highlight_new_sec"],
        "timeouts": cfg["timeouts"], "release": {k: v for k, v in cfg["release"].items() if not k.startswith("_")},
        "samples": samples,
    }
    app = Flask(__name__, template_folder=str(ROOT / "templates"))
    with app.test_request_context():
        for page in ("desk", "display"):
            html = render_template(f"{page}.html", config_json=json.dumps(client, ensure_ascii=False))
            html = html.replace('"/static/', '"static/')
            html = html.replace('<script src="static/js/common.js">',
                                '<script src="settings.js"></script>\n<script src="mock.js"></script>\n'
                                '<script src="static/js/common.js">')
            (out / f"{page}.html").write_text(html, encoding="utf-8")

    for sub in ("css", "js"):
        shutil.copytree(STATIC_DIR / sub, out / "static" / sub)
    shutil.copy(ROOT / "tools" / "preview" / "mock.js", out / "mock.js")
    shutil.copy(ROOT / "tools" / "preview" / "index.html", out / "index.html")
    settings = {
        "track": track, "max_chars": cfg["input"]["max_chars"],
        "min_pressing_sec": cfg["generation"]["min_pressing_sec"],
        "card_start_no": cfg["numbering"]["card_start_no"], "card_count": cfg["numbering"]["card_count"],
        "mobile_base_url": cfg["mobile"]["base_url"], "covers": covers, "generated": generated,
        "qr_image": "media/qr.png",
    }
    (out / "settings.js").write_text("window.MYCOVER_PREVIEW = " + json.dumps(settings, ensure_ascii=False) + ";\n",
                                     encoding="utf-8")
    print("プレビューを作りました：", out)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("使い方：python tools/build_preview.py <出力フォルダ>")
    main(Path(sys.argv[1]).resolve())
