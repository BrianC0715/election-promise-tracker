#!/usr/bin/env python3
"""Build the baseline data/mayors.json from per-county CEC bulletin extractions.

Usage:
  python tools/build_baseline.py <dir with <county>.json extraction files>

Each extraction file holds the winner's full platform transcript (from the
official 選舉公報) and the selected promises with verbatim quotes. The builder
cross-checks the winner and party against the published results table below,
resets every promise to NOT_STARTED (the new term starts 2026-12-25), and also
writes data/platforms/<county>.json so anyone can audit the selection.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.common import SOURCES_PATH, coverage_for, iso_now, load_json, save_json  # noqa: E402
from agent.validate_data import validate_data  # noqa: E402

# id, city, region, expected winner, expected party, incumbent, prefix, bulletin folder, bulletin base
COUNTIES = [
    ("taipei", "臺北市", "NORTH", "蔣萬安", "中國國民黨", True, "tpe", "03直轄市長", "臺北市市長"),
    ("newtaipei", "新北市", "NORTH", "李四川", "中國國民黨", False, "ntpc", "03直轄市長", "新北市市長"),
    ("taoyuan", "桃園市", "NORTH", "張善政", "中國國民黨", True, "ty", "03直轄市長", "桃園市市長"),
    ("taichung", "臺中市", "CENTRAL", "何欣純", "民主進步黨", False, "tc", "03直轄市長", "臺中市市長"),
    ("tainan", "臺南市", "SOUTH", "陳亭妃", "民主進步黨", False, "tn", "03直轄市長", "臺南市市長"),
    ("kaohsiung", "高雄市", "SOUTH", "賴瑞隆", "民主進步黨", False, "kh", "03直轄市長", "高雄市市長"),
    ("keelung", "基隆市", "NORTH", "謝國樑", "中國國民黨", True, "kl", "04縣市長", "基隆市市長"),
    ("hsinchu_city", "新竹市", "NORTH", "高虹安", "無黨籍", True, "hc", "04縣市長", "新竹市市長"),
    ("hsinchu_county", "新竹縣", "NORTH", "鄭朝方", "民主進步黨", False, "hcc", "04縣市長", "新竹縣縣長"),
    ("miaoli", "苗栗縣", "CENTRAL", "鍾東錦", "中國國民黨", True, "ml", "04縣市長", "苗栗縣縣長"),
    ("changhua", "彰化縣", "CENTRAL", "陳素月", "民主進步黨", False, "ch", "04縣市長", "彰化縣縣長"),
    ("nantou", "南投縣", "CENTRAL", "許淑華", "中國國民黨", True, "nt", "04縣市長", "南投縣縣長"),
    ("yunlin", "雲林縣", "CENTRAL", "劉建國", "民主進步黨", False, "yl", "04縣市長", "雲林縣縣長"),
    ("chiayi_city", "嘉義市", "SOUTH", "王美惠", "民主進步黨", False, "cyc", "04縣市長", "嘉義市市長"),
    ("chiayi_county", "嘉義縣", "SOUTH", "蔡易餘", "民主進步黨", False, "cy", "04縣市長", "嘉義縣縣長"),
    ("pingtung", "屏東縣", "SOUTH", "周春米", "民主進步黨", True, "pt", "04縣市長", "屏東縣縣長"),
    ("yilan", "宜蘭縣", "NORTH", "林國漳", "民主進步黨", False, "il", "04縣市長", "宜蘭縣縣長"),
    ("hualien", "花蓮縣", "EAST", "游淑貞", "中國國民黨", False, "hl", "04縣市長", "花蓮縣縣長"),
    ("taitung", "臺東縣", "EAST", "吳秀華", "中國國民黨", False, "tt", "04縣市長", "臺東縣縣長"),
    ("penghu", "澎湖縣", "ISLANDS", "陳振中", "中國國民黨", False, "ph", "04縣市長", "澎湖縣縣長"),
    ("kinmen", "金門縣", "ISLANDS", "陳玉珍", "中國國民黨", False, "km", "04縣市長", "金門縣縣長"),
    ("lienchiang", "連江縣", "ISLANDS", "王忠銘", "中國國民黨", True, "lc", "04縣市長", "連江縣縣長"),
]


def bulletin_url(folder: str, base: str) -> str:
    return "https://bulletin.cec.gov.tw/" + quote(f"01選舉公報/{folder}/115年/{base}.pdf")


# Term numbers as printed in each bulletin header (選舉公報標題).
TERM_LABELS = {
    "taipei": "臺北市第 9 屆市長", "newtaipei": "新北市第 5 屆市長", "taoyuan": "桃園市第 4 屆市長",
    "taichung": "臺中市第 5 屆市長", "tainan": "臺南市第 5 屆市長", "kaohsiung": "高雄市第 5 屆市長",
    "keelung": "基隆市第 20 屆市長", "hsinchu_city": "新竹市第 12 屆市長", "hsinchu_county": "新竹縣第 20 屆縣長",
    "miaoli": "苗栗縣第 20 屆縣長", "changhua": "彰化縣第 20 屆縣長", "nantou": "南投縣第 20 屆縣長",
    "yunlin": "雲林縣第 20 屆縣長", "chiayi_city": "嘉義市第 12 屆市長", "chiayi_county": "嘉義縣第 20 屆縣長",
    "pingtung": "屏東縣第 20 屆縣長", "yilan": "宜蘭縣第 20 屆縣長", "hualien": "花蓮縣第 20 屆縣長",
    "taitung": "臺東縣第 20 屆縣長", "penghu": "澎湖縣第 20 屆縣長", "kinmen": "金門縣第 9 屆縣長",
    "lienchiang": "連江縣第 9 屆縣長",
}
_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def term_number(label: str) -> int | None:
    import re
    m = re.search(r"第\s*([0-9一二三四五六七八九十]+)\s*屆", label or "")
    if not m:
        return None
    s = m.group(1)
    if s.isdigit():
        return int(s)
    if "十" in s:
        tens, _, ones = s.partition("十")
        return (_CN.get(tens, 1) if tens else 1) * 10 + (_CN.get(ones, 0) if ones else 0)
    return _CN.get(s)


def normalize_party(p: str) -> str:
    p = (p or "").strip()
    return "無黨籍" if p in ("", "無", "無黨籍", "無黨") else p


def main(src_dir: str) -> int:
    src = Path(src_dir)
    mayors, problems = [], []
    sources = load_json(SOURCES_PATH, {})
    platforms_dir = ROOT / "data" / "platforms"
    for cid, city, region, winner, party, incumbent, prefix, folder, base in COUNTIES:
        f = src / f"{cid}.json"
        if not f.exists():
            problems.append(f"{cid}: extraction file missing")
            continue
        x = json.loads(f.read_text(encoding="utf-8"))
        if x.get("winner") != winner:
            problems.append(f"{cid}: winner {x.get('winner')} != expected {winner}")
        got_party = normalize_party(x.get("party"))
        if got_party != party:
            problems.append(f"{cid}: party {got_party} != expected {party}")
        promises = []
        for p in x.get("promises", []):
            if not p["id"].startswith(prefix + "-"):
                problems.append(f"{cid}: promise id {p['id']} does not use prefix {prefix}")
            entry = {
                "id": p["id"], "category": p["category"], "title": p["title"].strip(), "target": (p.get("target") or "").strip(),
                "quote": p["quote"].strip(), "keywords": p["keywords"], "trackability": p.get("trackability", "medium"),
                "status": "NOT_STARTED", "progress": 0, "lastChanged": None, "evidence": [],
            }
            ctx = p.get("context")
            if ctx:  # incumbents: what was already done before the new term (shown on the site, not counted)
                if not (ctx.get("text") or "").strip() or not str(ctx.get("url", "")).startswith(("https://", "http://")):
                    problems.append(f"{cid}: {p['id']} context needs text and an http(s) url")
                entry["context"] = {"text": ctx["text"].strip(), "url": ctx["url"]}
            promises.append(entry)
        url = bulletin_url(folder, base)
        label = TERM_LABELS[cid]
        if term_number(x.get("termLabel", "")) not in (None, term_number(label)):
            problems.append(f"{cid}: term number in extraction '{x.get('termLabel')}' != '{label}'")
        mayors.append({
            "id": cid, "city": city, "region": region, "name": winner, "party": party, "incumbent": incumbent,
            "termLabel": label,
            "promiseSource": {"type": "中選會選舉公報", "url": url, "page": x.get("page", 1),
                              "transcriptMethod": x.get("transcriptMethod", ""),
                              **({"note": x["platformNote"].strip()} if (x.get("platformNote") or "").strip() else {})},
            "promises": promises,
            "coverage": coverage_for(cid, sources),
        })
        save_json(platforms_dir / f"{cid}.json", {
            "county": cid, "city": city, "winner": winner, "party": party, "termLabel": label,
            "source": {"type": "中選會選舉公報", "url": url, "page": x.get("page", 1)},
            "transcriptMethod": x.get("transcriptMethod"), "platformTranscript": x.get("platformTranscript", []),
            "notes": x.get("notes", ""),
        })
    now = iso_now()
    data = {
        "meta": {
            "electionDate": "2026-11-28", "termStart": "2026-12-25", "termEnd": "2030-12-24",
            "dataVersion": "v4.0-cec-bulletin", "lastUpdated": now, "lastRun": None, "lastRunSummary": None,
            "resultsNote": "當選人名單以中選會公告為準",
            "methodologyNote": "政見摘自中選會選舉公報；進度只採計新任期政府官方文件，每筆附原文與連結。",
        },
        "mayors": mayors,
    }
    if problems:
        print("PROBLEMS:\n" + "\n".join(problems))
        return 1
    errors = validate_data(data)
    if errors:
        print("INVALID:\n" + "\n".join(errors[:20]))
        return 1
    save_json(ROOT / "data" / "mayors.json", data)
    if not (ROOT / "data" / "changelog.json").exists():
        save_json(ROOT / "data" / "changelog.json", [])
    for name, default in (("seen.json", {}), ("review_queue.json", {"items": []})):
        if not (ROOT / "state" / name).exists():
            save_json(ROOT / "state" / name, default)
    print(f"OK: {len(mayors)} mayors, {sum(len(m['promises']) for m in mayors)} promises")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/home/antigravity/work/promises"))
