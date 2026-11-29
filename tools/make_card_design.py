"""カードのデザイン用に、No.1〜100 とひもづいた QR コードを作る（トークンは作らない・変えない）。

使い方（make_cards.bat でカードを発行したあとに、展示PCで）：
    py tools\\make_card_design.py
    py tools\\make_card_design.py --color "#3a0b12"     （QR の色を変える。背景は透明）

読み込むもの：data/cards/cards.csv（make_cards.py が作った、印刷するカードの No. とトークンと URL）
出力：data/cards/design/
  svg/card_0001.svg …   … Illustrator などで使うベクター（拡大しても荒れない。背景は透明）
  png/card_0001.png …   … 1200px 四方の画像（背景は透明）
  merge.csv              … InDesign・Illustrator のデータ結合用（No. と QR 画像のパス）
  check_sheet.png        … 全カードの QR と No. を並べた確認用の一覧（印刷前の照合に）

★ トークンは cards.csv のものをそのまま使う。新しく発行したり、Supabase を書き換えたりはしない。
"""
import argparse
import csv
import sys
from pathlib import Path

import qrcode
from PIL import Image, ImageColor, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mycover.config import DATA_DIR  # noqa: E402

# 印刷で読み取りやすいよう、誤り訂正は M（15%）、周りの余白（クワイエットゾーン）は規格どおり 4 マス
ERROR = qrcode.constants.ERROR_CORRECT_M
BORDER = 4


def make_qr(url):
    qr = qrcode.QRCode(error_correction=ERROR, border=BORDER)
    qr.add_data(url)
    qr.make(fit=True)
    return qr


def save_svg(qr, path, color):
    """QR の黒マスだけを指定の色で描く SVG（背景は描かない＝透明）。
    qrcode ライブラリの SVG 出力は版によって色が style で固定されることがあるため、自分で書き出す。"""
    m = qr.get_matrix()  # 余白込み
    n = len(m)
    d = "".join(f"M{x},{y}h1v1h-1z" for y, row in enumerate(m) for x, on in enumerate(row) if on)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="{n}mm" height="{n}mm" '
           f'viewBox="0 0 {n} {n}" shape-rendering="crispEdges"><path fill="{color}" d="{d}"/></svg>\n')
    path.write_text(svg, encoding="utf-8")


def save_png(qr, path, color, size=1200):
    """QR の黒マスだけを指定の色にした PNG（ほかは透明）。"""
    m = qr.get_matrix()
    n = len(m)
    mask = Image.new("L", (n, n), 0)
    px = mask.load()
    for y, row in enumerate(m):
        for x, on in enumerate(row):
            if on:
                px[x, y] = 255
    mask = mask.resize((size, size), Image.NEAREST)
    img = Image.new("RGBA", (size, size), ImageColor.getrgb(color)[:3] + (255,))
    img.putalpha(mask)  # QR の部分だけ色が付き、ほかは透明
    img.save(path)


def font(size):
    for name in ("YuGothM.ttc", "meiryo.ttc", "msgothic.ttc", "NotoSansCJK-Regular.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def check_sheet(rows, out, cols=10, cell=220):
    """全カードの QR と No. を並べた一覧（照合用）。"""
    lines = (len(rows) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell, lines * (cell + 40)), "white")
    draw = ImageDraw.Draw(sheet)
    f = font(22)
    for i, r in enumerate(rows):
        x, y = (i % cols) * cell, (i // cols) * (cell + 40)
        q = make_qr(r["url"]).make_image(fill_color="black", back_color="white").convert("RGB")
        sheet.paste(q.resize((cell - 20, cell - 20), Image.NEAREST), (x + 10, y + 10))
        draw.text((x + 14, y + cell - 6), r["display_no"], font=f, fill="black")
    sheet.save(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(DATA_DIR / "cards" / "cards.csv"), help="カードの CSV（既定：data/cards/cards.csv）")
    ap.add_argument("--out", default=str(DATA_DIR / "cards" / "design"), help="出力フォルダ（既定：data/cards/design）")
    ap.add_argument("--color", default="#000000", help="QR の色（例：#000000）。背景は透明")
    args = ap.parse_args()
    try:
        ImageColor.getrgb(args.color)
    except ValueError:
        print(f"色の指定がおかしいです：{args.color}（例：white / black / \"#3a0b12\"）")
        return 1

    src = Path(args.csv)
    if not src.exists():
        print(f"{src} がありません。先に make_cards.bat でカードを発行してください。")
        return 1
    with open(src, encoding="utf-8-sig", newline="") as f:
        rows = sorted(csv.DictReader(f), key=lambda r: int(r["card_no"]))
    if not rows:
        print("カードが 0 枚です。")
        return 1

    out = Path(args.out)
    (out / "svg").mkdir(parents=True, exist_ok=True)
    (out / "png").mkdir(parents=True, exist_ok=True)
    merge = []
    for r in rows:
        no = int(r["card_no"])
        name = Path(r["qr_file"]).stem if r.get("qr_file") else f"card_{no:04d}"
        qr = make_qr(r["url"])
        save_svg(qr, out / "svg" / f"{name}.svg", args.color)
        save_png(qr, out / "png" / f"{name}.png", args.color)
        merge.append({"No": r["display_no"], "番号": str(no), "URL": r["url"],
                      "@QR_SVG": str((out / "svg" / f"{name}.svg").resolve()),
                      "@QR_PNG": str((out / "png" / f"{name}.png").resolve())})
    with open(out / "merge.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(merge[0].keys()))
        w.writeheader()
        w.writerows(merge)
    check_sheet(rows, out / "check_sheet.png")
    print(f"カード {len(rows)} 枚分の QR を作りました → {out}")
    print("  svg/：Illustrator などで使うベクター（背景は透明）")
    print("  png/：1200px の画像（背景は透明）")
    print("  merge.csv：データ結合用（No.・番号・URL・QR 画像のパス）")
    print("  check_sheet.png：全カードの一覧（No. と QR の対応を照合する用）")
    print("★ トークンは cards.csv のまま。印刷するカードと Supabase の登録は変わっていません。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
