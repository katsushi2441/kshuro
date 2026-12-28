#!/usr/bin/env python3
"""配布ZIP（kappstore 同梱物）を作る（2026-12-05）。

  /usr/bin/python3 scripts/make_zip.py   → outputs/kurage-shuro-navi.zip

**作る前に携帯番号が残っていないか確かめ、残っていたら止まる。**
2026-12-01 に公開版のデータから携帯番号を消したが、9/21 に作った配布ZIPは古いデータのままで、
携帯らしい番号が999件入っていた（2026-12-05 に気づいた）。データを直したら、このスクリプトで ZIP も作り直す。
"""
from __future__ import annotations

import shutil
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = "kurage-shuro-navi"
OUT = ROOT / "outputs" / f"{TOP}.zip"
sys.path.insert(0, str(ROOT / "scripts"))
from build_db import MOBILE_RE  # noqa: E402  消すときと同じ決まりで確かめる


def bundle_db(src: Path) -> Path:
    """配布用の SQLite。others 表（当社のサイトの kghome・khoudei の番号へのリンク）を外す。
    お客様のサーバーには kghome.php・khoudei.php が無く、リンクが切れるため。表が無いと、事業所ページの
    「同じ法人の住まいと、近くのグループホーム」の段は出ない（kshuro.php は表が無くても動く）。"""
    if not src.exists():
        return src
    dst = ROOT / "outputs" / "kshuro_bundle.sqlite"
    dst.parent.mkdir(exist_ok=True)
    shutil.copyfile(src, dst)
    c = sqlite3.connect(str(dst))
    c.execute("DROP TABLE IF EXISTS others")
    c.commit(); c.execute("VACUUM"); c.close()
    return dst


def main() -> int:
    data = ROOT / "php" / "kshuro_data"
    files = [
        (ROOT / "php" / "LICENSE", "LICENSE"),
        (ROOT / "php" / "README.md", "README.md"),
        (ROOT / "php" / "kshuro.php", "kshuro.php"),
        (ROOT / "php" / "kshuro_mcp.php", "kshuro_mcp.php"),
        (data / ".htaccess", "kshuro_data/.htaccess"),
        (bundle_db(data / "kshuro.sqlite"), "kshuro_data/kshuro.sqlite"),
        (ROOT / "outputs" / "kshuro_ogp.png", "images/ogp/kshuro.png"),
        (ROOT / "scripts" / "fetch_sfk.py", "scripts/fetch_sfk.py"),
        (ROOT / "scripts" / "build_db.py", "scripts/build_db.py"),
        (ROOT / "data" / "closed.json", "data/closed.json"),
        # 事業所ページの番号の表。無いと build_db.py で作り直したときに番号が同梱のデータとずれる（2026-12-29）
        (ROOT / "data" / "office_ids.tsv", "data/office_ids.tsv"),
    ]
    missing = [str(s) for s, _ in files if not s.exists()]
    if missing:
        print("!! 無いファイル:", *missing, sep="\n  ", file=sys.stderr)
        return 1
    c = sqlite3.connect(str(data / "kshuro.sqlite"))
    left = sum(1 for row in c.execute("SELECT tel, fax, addr, note FROM offices") for v in row if isinstance(v, str) and MOBILE_RE.search(v))
    c.close()
    if left:
        print(f"!! 携帯番号が {left} 件残っている。scripts/build_db.py --scrub-only を先に", file=sys.stderr)
        return 1
    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for src, name in files:
            z.write(src, f"{TOP}/{name}")
    with zipfile.ZipFile(OUT) as z:
        for i in z.infolist():
            print(f"  {i.file_size:>11,}B  {i.filename}")
    print(f"→ {OUT}  {OUT.stat().st_size / 1e6:.1f}MB（携帯番号 0件を確かめた）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
