#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WAM NET のオープンデータ CSV から、画面が読む SQLite を作る。

  /usr/bin/python3 scripts/build_db.py
  → php/kshuro_data/kshuro.sqlite

入力は scripts/fetch_sfk.py が /mnt/data/kshuro/raw に落とした ZIP。
扱うのは就労系4種別（就労移行支援・就労継続支援A型・就労継続支援B型・就労定着支援）。

CSV の文字コードは **UTF-8（BOM付き）**。cp932 でも decode 自体は通ってしまい、
列名が化けたまま動くので、BOM を見て決める（推測で cp932 を決め打ちしない）。

テーブルは3つ。
  offices … 最新時点の全事業所（画面の主役）。緯度経度は全件入っている。
  counts  … 時点 × 種別 × 市区町村 の公表件数（増減を数えるため）。
  gone    … 前に載っていて最新には載っていない事業所番号（最後に載った時点つき）。

**増減の言い方に気をつける。** 公表件数は 2021年11月の B型 13,245 から
2026年3月の 20,783 まで増えているが、これは事業所が 57% 増えたのではなく、
**自治体の登録が進んだぶんが混ざっている**。だから画面では
  - 全国の推移 = 「公表された件数」（事業所数とは言わない）
  - 市区町村の比較 = 「前の時点に載っていて、今の時点に載っていない事業所」
    （＝公表データから消えた。廃止と決めつけない）
と書き分ける。ここを混ぜると、廃止していない事業所を廃止したことにしてしまう。
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = Path(os.environ.get("KSHURO_RAW_DIR", "/mnt/data/kshuro/raw"))
OUT_DIR = ROOT / "php" / "kshuro_data"
OUT = OUT_DIR / "kshuro.sqlite"
KINDS = {"60": "就労移行支援", "45": "就労継続支援A型", "46": "就労継続支援B型", "62": "就労定着支援"}
SRC_URL = "https://www.wam.go.jp/content/wamnet/pcpub/top/sfkopendata/"
ATTRIBUTION = "出典: 障害福祉サービス等情報公表システム（独立行政法人福祉医療機構 WAM NET）のオープンデータを加工して作成"

# 事業所名から「芯」を作る。同名の別事業所を切り分けるため（khokan と同じ考え方）。
STRIP = re.compile(
    r"(就労継続支援Ａ型事業所|就労継続支援A型事業所|就労継続支援Ｂ型事業所|就労継続支援B型事業所"
    r"|就労移行支援事業所|就労定着支援事業所|多機能型事業所|障害者就労支援事業所|就労支援事業所"
    r"|就労継続支援Ａ型|就労継続支援A型|就労継続支援Ｂ型|就労継続支援B型|就労移行支援|就労定着支援"
    r"|指定障害福祉サービス事業所|障害福祉サービス事業所|事業所|作業所|株式会社|合同会社|有限会社|合資会社"
    r"|社会福祉法人|医療法人社団|医療法人財団|医療法人|一般社団法人|一般財団法人|公益社団法人|公益財団法人"
    r"|特定非営利活動法人|ＮＰＯ法人|NPO法人|生活協同組合)")
PUNCT = re.compile(r"[\s　・（）()「」『』\[\]【】〔〕\-－‐–—~〜～/／,，.．]")

PREFS = ("北海道 青森県 岩手県 宮城県 秋田県 山形県 福島県 茨城県 栃木県 群馬県 埼玉県 千葉県 東京都 "
         "神奈川県 新潟県 富山県 石川県 福井県 山梨県 長野県 岐阜県 静岡県 愛知県 三重県 滋賀県 京都府 "
         "大阪府 兵庫県 奈良県 和歌山県 鳥取県 島根県 岡山県 広島県 山口県 徳島県 香川県 愛媛県 高知県 "
         "福岡県 佐賀県 長崎県 熊本県 大分県 宮崎県 鹿児島県 沖縄県").split()


def read_csv(path: Path) -> list[dict]:
    with zipfile.ZipFile(path) as z:
        raw = z.read(z.namelist()[0])
    if raw[:3] == b"\xef\xbb\xbf":
        text = raw.decode("utf-8-sig")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp932", "replace")
    return list(csv.DictReader(io.StringIO(text)))


def name_core(name: str) -> str:
    return PUNCT.sub("", STRIP.sub("", name)).strip()


def split_pref(addr: str) -> tuple[str, str]:
    """事業所住所（市区町村）を 都道府県 と 市区町村 に割る。政令市は「市」まで＋区。"""
    for p in PREFS:
        if addr.startswith(p):
            return p, addr[len(p):]
    return "", addr


def city_key(city: str) -> str:
    """政令市・東京23区をまたいで数えるためのキー。名古屋市中区 → 名古屋市。"""
    m = re.match(r"^(.+?市)(.+区)$", city)
    return m.group(1) if m else city


def timepoints() -> list[str]:
    return sorted(d.name for d in RAW.iterdir() if d.is_dir() and re.fullmatch(r"\d{6}", d.name))


def schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    DROP TABLE IF EXISTS offices;
    CREATE TABLE offices (
      id INTEGER PRIMARY KEY,
      kind TEXT NOT NULL,              -- 就労継続支援A型 など
      office_no TEXT,                  -- 事業所番号（従たる事業所は同じ番号を共有する）
      name TEXT NOT NULL, name_kana TEXT, name_core TEXT,
      corp TEXT, corp_no TEXT, corp_url TEXT,
      pref TEXT, city TEXT, city_key TEXT, addr TEXT,
      tel TEXT, fax TEXT, url TEXT,
      lat REAL, lon REAL,
      capacity INTEGER,
      hours_weekday TEXT, hours_sat TEXT, hours_sun TEXT, hours_holiday TEXT,
      closed TEXT, note TEXT,
      designator TEXT, area_code TEXT,
      wd_end INTEGER,                  -- 平日の終わりの時刻（0時からの分）。地域の中での比較に使う
      sat_open INTEGER, hol_open INTEGER,
      geo_rough INTEGER DEFAULT 0);    -- 違う住所が3つ以上同じ座標に重なっている（区役所などの代表点）。距離を出さない
    CREATE INDEX offices_city ON offices(pref, city_key);
    CREATE INDEX offices_place ON offices(pref, city, addr);
    CREATE INDEX offices_kind ON offices(kind);
    CREATE INDEX offices_core ON offices(name_core);
    CREATE INDEX offices_geo ON offices(lat, lon);

    -- 時点ごとの公表件数。**事業所数ではなく「公表された件数」**として画面に出す。
    DROP TABLE IF EXISTS counts;
    CREATE TABLE counts (
      tp TEXT NOT NULL, kind TEXT NOT NULL,
      pref TEXT, city_key TEXT, n INTEGER NOT NULL);
    CREATE INDEX counts_city ON counts(pref, city_key, kind, tp);
    CREATE INDEX counts_tp ON counts(tp, kind);

    -- 前に公表されていて、最新時点には載っていない事業所番号。
    -- **廃止とは書かない。**「公表データから消えた」までしか分からない。
    DROP TABLE IF EXISTS gone;
    CREATE TABLE gone (
      kind TEXT NOT NULL, office_no TEXT, name TEXT,
      pref TEXT, city TEXT, city_key TEXT,
      capacity INTEGER,              -- 最後に公表されたときの定員。**働いていた人数ではない**
      last_tp TEXT NOT NULL);
    CREATE INDEX gone_city ON gone(pref, city_key);
    CREATE INDEX gone_tp ON gone(last_tp);

    DROP TABLE IF EXISTS meta;
    CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
    """)


def to_int(s: str):
    s = (s or "").strip()
    return int(s) if s.isdigit() else None



# 携帯電話の番号（070・080・090）は載せない（2026-12-01）。
# 公表データには事業所の電話として個人の携帯が入っていることがあり、元役員の個人の番号に
# 問い合わせの電話がかかっているという申し出があった。電話・FAX の欄は番号ごと消し、
# 住所・備考に書き込まれた番号はその部分だけ消す。全角数字・かっこ区切りも拾う。0800（フリーダイヤル）は携帯ではないので消さない。
# 2026-12-05 追加: 桁の欠けた携帯（070/080/090 のあとに区切りと7〜8桁。例 090-1234-567）も消す。
# 3桁の直後に区切りがあるものと、区切りなしで10〜12桁のもの。4桁目が0の 0800（フリーダイヤル）には当たらない。
MOBILE_RE = re.compile(r"(?:(?<!\d)[0０][789７８９][0０]\D{0,2}[1-9１-９]\d{3}\D{0,2}\d{4}(?!\d))|(?:(?<!\d)[0０][789７８９][0０][-－ー‐ 　()（）]{1,2}\d{4}\D{0,2}\d{3,4}(?!\d))|(?:(?<!\d)[0０][789７８９][0０][1-9１-９]\d{6,8}(?!\d))")
MOBILE_NOTE = "（携帯番号は掲載していません）"


def scrub_mobile(db) -> int:
    n = 0
    rows = db.execute("SELECT rowid, tel, fax, addr, note FROM offices").fetchall()
    for row in rows:
        rowid, vals = row[0], list(row[1:])
        new = []
        for i, v in enumerate(vals):
            if not isinstance(v, str) or not MOBILE_RE.search(v):
                new.append(v); continue
            if i < 2:
                v = MOBILE_RE.sub("", v).strip(" 　/／,、・")
            elif ['addr', 'note'][i - 2].startswith("addr"):
                v = MOBILE_RE.sub("", v).strip()
            else:
                v = MOBILE_RE.sub(MOBILE_NOTE, v)
                v = re.sub(r"[（(]\s*" + re.escape(MOBILE_NOTE) + r"\s*[）)]", MOBILE_NOTE, v)  # かっこの二重を防ぐ
            new.append(v)
        if new != vals:
            db.execute("UPDATE offices SET tel=?, fax=?, addr=?, note=? WHERE rowid=?", (*new, rowid))
            n += 1
    return n


# 廃止が自治体の公報・告示で確かめられた事業所（data/closed.json）。公表データは年2回なので、廃止が載るまで最長で半年遅れる。
# 告示など公の資料で確かめたものだけを足す（申し出だけでは足さない）。offices から closed へ移すので、
# 一覧・検索・API・CSV・サイトマップから外れ、/office/<id> は「廃止されました」の画面になる（2026-12-28）。
CLOSED = ROOT / "data" / "closed.json"


def apply_closed(db) -> int:
    db.execute("""CREATE TABLE IF NOT EXISTS closed (
      id INTEGER PRIMARY KEY, kind TEXT NOT NULL, office_no TEXT, name TEXT NOT NULL, corp TEXT,
      pref TEXT, city TEXT, city_key TEXT, lat REAL, lon REAL,
      closed_on TEXT NOT NULL, source TEXT NOT NULL, source_url TEXT)""")
    n = 0
    for c in json.loads(CLOSED.read_text(encoding="utf-8")) if CLOSED.exists() else []:
        key = (c["kind"], c["office_no"])
        n += db.execute("""INSERT OR REPLACE INTO closed
            SELECT id,kind,office_no,name,corp,pref,city,city_key,lat,lon,?,?,? FROM offices WHERE kind=? AND office_no=?""",
                        (c["closed_on"], c["source"], c.get("source_url", ""), *key)).rowcount
        db.execute("DELETE FROM offices WHERE kind=? AND office_no=?", key)
        db.execute("DELETE FROM gone WHERE kind=? AND office_no=?", key)   # 「理由は分からない」の一覧には入れない
    db.execute("UPDATE meta SET v=(SELECT count(*) FROM offices) WHERE k='offices'")
    return n


# ── 事業所ページの番号を固定する（2026-12-29）─────────────────────────
# 以前は INTEGER PRIMARY KEY の挿入順で番号が決まり、データを入れ替えるたびに /office/番号 が別の事業所を指していた
# （2026-12-19 の入れ替えで、前の番号のほとんどが別の事業所になった）。Google に登録された URL が別の事業所になるので、
# 番号は data/office_ids.tsv に残して使い回す。一度使った番号は、事業所が消えても別の事業所に回さない。
# 最初は 12/19 より前の SQLite（9月の公開から Google が見ていた番号）から作る。khoudei と同じ決まり。
import unicodedata as _ud

IDMAP = ROOT / "data" / "office_ids.tsv"
ID_SEED = OUT_DIR / (OUT.stem + ".sqlite.bak_20261219")


def _nk(s: str) -> str:
    return re.sub(r"\s+", "", _ud.normalize("NFKC", s or ""))


def fix_ids(conn) -> None:
    """offices を入れ終えた直後に呼ぶ。挿入順の番号を、番号の表の番号に付け替える。"""
    if IDMAP.exists():
        idmap = []
        for ln in IDMAP.read_text(encoding="utf-8").splitlines()[1:]:
            k, no, nm, i = ln.split("\t")
            idmap.append((k, no, nm, int(i)))
    elif ID_SEED.exists():
        c = sqlite3.connect(ID_SEED)
        idmap = [(k, no or "", _nk(nm), int(i)) for i, k, no, nm in c.execute("SELECT id, kind, office_no, name FROM offices")]
        c.close()
        print(f"  番号の表を {ID_SEED.name} から作った（{len(idmap):,}件）")
    else:
        idmap = []
    exact: dict = {}
    by_no: dict = {}
    for k, no, nm, i in idmap:
        exact.setdefault((k, no, nm), []).append(i)
        if no:
            by_no.setdefault((k, no), []).append(i)
    rows = conn.execute("SELECT id, kind, coalesce(office_no,''), name FROM offices ORDER BY id").fetchall()
    old_max = max([i for *_, i in idmap] or [0])
    nxt = old_max + 1
    used: set = set(); new_id: dict = {}; added = []
    for rid, k, no, nm in rows:                      # 1回目: 名前まで一致
        for i in exact.get((k, no, _nk(nm)), []):
            if i not in used:
                new_id[rid] = i; used.add(i); break
    renamed = 0
    for rid, k, no, nm in rows:                      # 2回目: 名前が変わった（同じ種別・事業所番号の番号が1つだけ空いている）
        if rid in new_id:
            continue
        cand = [i for i in by_no.get((k, no), []) if i not in used]
        if len(cand) == 1:
            new_id[rid] = cand[0]; used.add(cand[0]); added.append((k, no, _nk(nm), cand[0])); renamed += 1
    for rid, k, no, nm in rows:                      # 3回目: 新しい事業所
        if rid not in new_id:
            new_id[rid] = nxt; used.add(nxt); added.append((k, no, _nk(nm), nxt)); nxt += 1
    off = nxt + 10_000_000
    conn.execute("UPDATE offices SET id = id + ?", (off,))
    conn.executemany("UPDATE offices SET id = ? WHERE id = ?", [(n, rid + off) for rid, n in new_id.items()])
    print(f"  番号: 前と同じ {len(rows) - len(added):,}・名前が変わって引き継いだ {renamed:,}・新しい事業所 {len(added) - renamed:,}")
    IDMAP.parent.mkdir(parents=True, exist_ok=True)
    seen = set(); lines = ["kind\toffice_no\tname\tid"]
    for e in idmap + added:
        if e not in seen:
            seen.add(e); lines.append("\t".join(map(str, e)))
    IDMAP.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── 時間帯 ─────────────────────────────────────────────
def norm_hours(s: str) -> str:
    s = _ud.normalize("NFKC", s or "")
    s = re.sub(r"[〜～~ー−–—‐]", "-", s)
    return re.sub(r"\s+", "", s)


def end_minutes(s: str):
    """「09:00-17:30」「10:00-12:00,13:00-18:00」の一番遅い終わりの時刻（分）。読めなければ None。"""
    ends = [int(h) * 60 + int(m) for h, m in re.findall(r"-(\d{1,2}):(\d{2})", norm_hours(s))]
    return max(ends) if ends else None


def fill_hours(conn) -> None:
    rows = conn.execute("SELECT id, hours_weekday, hours_sat, hours_holiday FROM offices").fetchall()
    conn.executemany("UPDATE offices SET wd_end=?, sat_open=?, hol_open=? WHERE id=?",
                     [(end_minutes(w), 1 if (s or "").strip() else 0, 1 if (h or "").strip() else 0, i) for i, w, s, h in rows])


# ── 公表データでの履歴（11時点）── khoudei と同じ決まり ─────────────
# 事業所番号は「従たる事業所」と共有されることがあるので、その時点・種別で番号が1件だけのときだけ追う。
# 公表された時点は開設日ではない（自治体の登録が遅れた分も混ざる）。画面でもそう書く。
HIST_FIELDS = ("name", "corp", "capacity", "hours")


def _nkl(s: str) -> str:
    return _nk(s).lower()


def corp_norm(s: str) -> str:
    s = _nk(s)
    for a, b in (("(株)", "株式会社"), ("(有)", "有限会社"), ("(同)", "合同会社"), ("(福)", "社会福祉法人"), ("(特非)", "特定非営利活動法人")):
        s = s.replace(a, b)
    return s.lower()


def build_history(conn, tps) -> int:
    conn.executescript("""DROP TABLE IF EXISTS history;
    CREATE TABLE history (kind TEXT NOT NULL, office_no TEXT NOT NULL, first_tp TEXT NOT NULL, n_tp INTEGER NOT NULL,
      changes TEXT NOT NULL, PRIMARY KEY (kind, office_no));""")
    seq: dict = {}
    shared: set = set()
    for tp in tps:
        for code, kind in KINDS.items():
            p = RAW / tp / f"{tp}_{code}.zip"
            if not p.exists():
                continue
            seen: dict = {}
            for r in read_csv(p):
                no = r["事業所番号"].strip()
                if not no:
                    continue
                if no in seen:
                    shared.add((kind, no)); continue
                seen[no] = r
            for no, r in seen.items():
                seq.setdefault((kind, no), []).append((tp, {
                    "name": (r["事業所の名称"].strip(), _nkl(r["事業所の名称"])),
                    "corp": (r["法人の名称"].strip(), corp_norm(r["法人の名称"])),
                    "capacity": (r["定員"].strip(), r["定員"].strip()),
                    "hours": (r["利用可能な時間帯（平日）"].strip(), norm_hours(r["利用可能な時間帯（平日）"])),
                }))
    n = 0
    for kind, no in conn.execute("SELECT DISTINCT kind, office_no FROM offices WHERE office_no <> ''").fetchall():
        if (kind, no) in shared or (kind, no) not in seq:
            continue
        s = seq[(kind, no)]
        ch = []
        for (tp0, a), (tp1, b) in zip(s, s[1:]):
            for f in HIST_FIELDS:
                if a[f][1] != b[f][1] and a[f][1] and b[f][1]:
                    ch.append([tp1, f, a[f][0], b[f][0]])
        conn.execute("INSERT INTO history VALUES (?,?,?,?,?)", (kind, no, s[0][0], len(s), json.dumps(ch, ensure_ascii=False)))
        n += 1
    return n


# ── 同じ法人の放課後等デイ・グループホーム（khoudei・kghome の SQLite から）──────────
# 子どものころの通い先と、働きながらの住まいを、同じ法人と近くで探せるようにする。
# **khoudei・kghome の番号はあちらの SQLite のもの（番号の表で固定済み）。** あちらを作り直したら、こちらも作り直す。
OTHERS = {"khoudei": Path(os.environ.get("KHOUDEI_DB", ROOT.parent / "khoudei/php/khoudei_data/khoudei.sqlite")),
          "kghome": Path(os.environ.get("KGHOME_DB", ROOT.parent / "kghome/php/kghome_data/kghome.sqlite"))}


def build_others(conn) -> int:
    conn.executescript("""DROP TABLE IF EXISTS others;
    CREATE TABLE others (navi TEXT NOT NULL, oid INTEGER NOT NULL, kind TEXT, name TEXT, corp TEXT, corp_no TEXT,
      pref TEXT, city TEXT, addr TEXT, lat REAL, lon REAL, capacity INTEGER, geo_rough INTEGER DEFAULT 0);
    CREATE INDEX others_corp ON others(corp_no);
    CREATE INDEX others_geo ON others(lat, lon);""")
    n = 0
    for navi, path in OTHERS.items():
        if not path.exists():
            print(f"  ! {navi} の SQLite が無い（{path}）。同じ法人の欄は出ない")
            continue
        c = sqlite3.connect(path)
        rows = c.execute("SELECT id, kind, name, corp, corp_no, pref, city, addr, lat, lon, capacity FROM offices").fetchall()
        c.close()
        conn.executemany("INSERT INTO others VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)", [(navi, *r) for r in rows])
        n += len(rows)
    return n


def mark_rough_geo(conn) -> int:
    """公表データの緯度経度には、区役所などの代表点で入っているものがある（違う住所が何十件も同じ点に重なる）。
    そういう点からの距離は「0.0 km」のように誤って見えるので、画面で距離を出さない印を付ける。"""
    pts: dict = {}
    for t in ("offices", "others"):
        for lat, lon, a in conn.execute(f"SELECT lat, lon, coalesce(pref,'')||coalesce(city,'')||coalesce(addr,'') FROM {t} WHERE lat IS NOT NULL"):
            pts.setdefault((round(lat, 6), round(lon, 6)), set()).add(_nk(a))
    rough = [k for k, v in pts.items() if len(v) >= 3]
    n = 0
    for t in ("offices", "others"):
        for lat, lon in rough:
            n += conn.execute(f"UPDATE {t} SET geo_rough=1 WHERE round(lat,6)=? AND round(lon,6)=?", (lat, lon)).rowcount
    return n


def main() -> int:
    tps = timepoints()
    if not tps:
        print(f"生データが無い。先に fetch_sfk.py を実行する（{RAW}）", file=sys.stderr)
        return 2
    latest = tps[-1]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()
    conn = sqlite3.connect(OUT)
    schema(conn)

    n_off = 0
    for code, kind in KINDS.items():
        p = RAW / latest / f"{latest}_{code}.zip"
        if not p.exists():
            print(f"  ! {kind}: {p} が無い", file=sys.stderr)
            continue
        for r in read_csv(p):
            pref, city = split_pref(r["事業所住所（市区町村）"])
            conn.execute("""INSERT INTO offices
                (kind,office_no,name,name_kana,name_core,corp,corp_no,corp_url,
                 pref,city,city_key,addr,tel,fax,url,lat,lon,capacity,
                 hours_weekday,hours_sat,hours_sun,hours_holiday,closed,note,designator,area_code)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                kind, r["事業所番号"].strip(), r["事業所の名称"].strip(), r["事業所の名称_かな"].strip(),
                name_core(r["事業所の名称"]), r["法人の名称"].strip(), r["法人番号"].strip(), r["法人URL"].strip(),
                pref, city, city_key(city), r["事業所住所（番地以降）"].strip(),
                r["事業所電話番号"].strip(), r["事業所FAX番号"].strip(), r["事業所URL"].strip(),
                float(r["事業所緯度"]) if r["事業所緯度"].strip() else None,
                float(r["事業所経度"]) if r["事業所経度"].strip() else None,
                to_int(r["定員"]),
                r["利用可能な時間帯（平日）"].strip(), r["利用可能な時間帯（土曜）"].strip(),
                r["利用可能な時間帯（日曜）"].strip(), r["利用可能な時間帯（祝日）"].strip(),
                r["定休日"].strip(), r["利用可能曜日特記事項（留意事項）"].strip(),
                r["指定機関名"].strip(), r["都道府県コード又は市区町村コード"].strip()))
            n_off += 1

    fix_ids(conn)
    fill_hours(conn)

    # 時点ごとに、(1) 市区町村別の件数を数え、(2) 事業所番号がいつ最後に載ったかを覚える。
    # 生データを丸ごと持つと 60MB を超える。画面が要るのはこの2つだけ。
    n_counts = 0
    last_seen: dict[tuple[str, str], tuple[str, str, str, str, str, object]] = {}
    for tp in tps:
        for code, kind in KINDS.items():
            p = RAW / tp / f"{tp}_{code}.zip"
            if not p.exists():
                continue
            tally: dict[tuple[str, str], int] = {}
            for r in read_csv(p):
                pref, city = split_pref(r["事業所住所（市区町村）"])
                ck = city_key(city)
                tally[(pref, ck)] = tally.get((pref, ck), 0) + 1
                no = r["事業所番号"].strip()
                if no:
                    last_seen[(kind, no)] = (tp, r["事業所の名称"].strip(), pref, city, ck, to_int(r["定員"]))
            for (pref, ck), n in tally.items():
                conn.execute("INSERT INTO counts (tp,kind,pref,city_key,n) VALUES (?,?,?,?,?)", (tp, kind, pref, ck, n))
                n_counts += 1

    latest_nos = {(k, no) for k, no in conn.execute("SELECT kind, office_no FROM offices WHERE office_no <> ''")}
    n_gone = 0
    for (kind, no), (tp, name, pref, city, ck, cap) in last_seen.items():
        if (kind, no) in latest_nos:
            continue
        conn.execute("INSERT INTO gone (kind,office_no,name,pref,city,city_key,capacity,last_tp) VALUES (?,?,?,?,?,?,?,?)",
                     (kind, no, name, pref, city, ck, cap, tp))
        n_gone += 1

    meta = {
        "latest_tp": latest,
        "latest_label": f"{latest[:4]}年{int(latest[4:]):d}月末時点",
        "timepoints": json.dumps(tps),
        "kinds": json.dumps(list(KINDS.values()), ensure_ascii=False),
        "offices": str(n_off),
        "counts_rows": str(n_counts),
        "gone_rows": str(n_gone),
        "source_url": SRC_URL,
        "attribution": ATTRIBUTION,
        "built_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    conn.executemany("INSERT INTO meta (k,v) VALUES (?,?)", list(meta.items()))
    print(f"公表データでの履歴 {build_history(conn, tps):,}件")
    print(f"同じ法人・近くの放課後等デイとグループホーム {build_others(conn):,}件")
    print(f"位置が大まかな（代表点の）事業所 {mark_rough_geo(conn):,}件")
    print(f"携帯番号を消した行 {scrub_mobile(conn)}")
    print(f"廃止を確かめて外した事業所 {apply_closed(conn)}")
    conn.commit()

    # 検算: 種別ごとの件数が CSV の行数と一致するか
    print(f"最新時点 {latest} / 事業所 {n_off:,}件 / 件数表 {n_counts:,}行 / 消えた番号 {n_gone:,}件")
    for kind, n, ncity, cap in conn.execute(
            "SELECT kind, count(*), count(DISTINCT pref||city_key), sum(capacity IS NOT NULL) FROM offices GROUP BY kind"):
        print(f"  {kind}: {n:,}件 / {ncity:,}市区町村 / 定員あり {cap:,}")
    miss = conn.execute("SELECT count(*) FROM offices WHERE lat IS NULL OR lon IS NULL").fetchone()[0]
    print(f"  緯度経度が無い: {miss}件")
    conn.execute("VACUUM")
    conn.close()
    print(f"→ {OUT} ({OUT.stat().st_size/1048576:.1f}MB)")
    return 0


if __name__ == "__main__":
    if "--scrub-only" in sys.argv:  # 作り直さず、いまの SQLite から携帯番号だけ消す
        import sqlite3 as _s
        _c = _s.connect(str(OUT))
        print(f"携帯番号を消した行 {scrub_mobile(_c)}"); _c.commit(); _c.execute("VACUUM"); _c.close(); sys.exit(0)
    if "--closed-only" in sys.argv:  # 作り直さず、いまの SQLite に data/closed.json だけ当てる
        _c = sqlite3.connect(str(OUT))
        print(f"廃止を確かめて外した事業所 {apply_closed(_c)}"); _c.commit(); _c.execute("VACUUM"); _c.close(); sys.exit(0)
    raise SystemExit(main())
