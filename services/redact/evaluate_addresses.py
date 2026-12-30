"""Measure the addresses Apple's on-device model finds in text beside the rules, on invented sentences and forms.

    scripts/setup.sh    # builds the helper
    uv run --locked --project services/redact python services/redact/evaluate_addresses.py

Counted as painted: the characters of an address that the rules, or the rules and the model, would cover. The texts
that hold no address have what is easily taken for one: a company, a station, a road, a date, a number of an order.
It reads no picture; services/redact/evaluate.py measures the whole service on drawn pages. Run it again after an
update of macOS, which may bring another model. The wording of the question was chosen on another set, so do not tune
it against this one. All of it is made up; the numbers are not the accuracy on real paperwork.
"""
from __future__ import annotations

import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "redact" / "src")]

import redaction  # noqa: E402
from redaction.names import HELPER  # noqa: E402
from redaction.plan import address_hits  # noqa: E402

SEED = 20261230
REPEATS = 5  # of every template that holds an address

# {n} a number; what each kind of address leaves out is what the rules look for
ADDRESSES = {
    "road": ["臺北市大安區和平東路二段{n}巷{n}號3樓之2", "台中市北屯區崇德路三段{n}號", "高雄市三民區建國一路{n}號8樓",
             "新北市三重區重新路{n}號"],
    "village": ["雲林縣古坑鄉華山村{n}號", "臺東縣卑南鄉溫泉村龍泉{n}號", "苗栗縣公館鄉福基村12鄰{n}號",
                "嘉義縣阿里山鄉達邦村3鄰{n}號", "澎湖縣湖西鄉北寮村{n}號之1", "宜蘭縣三星鄉大隱村{n}號"],
    "place": ["彰化縣鹿港鎮頂番婆{n}號", "臺南市七股區三股子{n}號", "新竹縣湖口鄉工業區{n}號", "金門縣金寧鄉頂埔下{n}號"],
    "chinese": ["南投縣埔里鎮珠格里六鄰二十三號", "花蓮縣光復鄉大富村一百零五號"],
    "english": ["No. {n}, Sec. 2, Zhongshan N. Rd., Taipei City", "{n} Harbour View Street, Springfield 40213",
                "7F., No. {n}, Minsheng Rd., Banqiao Dist., New Taipei City"],
}
AROUND = ["地址：{a}", "住在{a}的居民已完成登記。", "請於上午九時前送達{a}，並由現場人員簽收。", "營業處所 {a}",
          "清運單\n品名 廢木材\n地點\n{a}\n重量 1,250 公斤\n訂單編號 PO202603021185"]
WITHOUT = [
    "大安環保股份有限公司", "華南商業銀行和平分行", "台灣高鐵左營站2號出口", "安平港第三號碼頭", "忠孝復興站出口右轉",
    "由中山北路往民權東路方向", "國道一號北上 123 公里處", "台61線 45 公里", "台北市政府環境保護局", "信義鄉公所",
    "日期 2026年3月2日", "統一編號 12345675", "訂單編號 PO202603021185", "車號 ABC-1234", "重量 1,250 公斤",
    "金額 NT$ 3,250,100", "分機 231", "第二會議室", "3樓會議室請勿飲食。", "A棟5樓茶水間", "府環字第1150012345號",
    "發票號碼 AB-12345678", "第28條第1項第3款", "本公司於桃園、臺中及高雄設有分公司。", "南投縣今日降雨 120 毫米。",
    "花蓮縣秀林鄉農會", "嘉義縣阿里山鄉茶葉比賽，共 45 件入選。", "屏東縣滿州鄉公所網站", "北區第3標案", "5號倉庫",
    "批號 20260302-15", "Ship to Warehouse B, Gate 4.", "Taipei Main Station", "Invoice No. 20260315", "Monday, March 2",
    "清運單\n品名 廢木材\n重量 1,250 公斤\n司機 已簽名\n訂單編號 PO202603021185\n日期 2026年3月2日",
]


def texts() -> list[tuple[str, str, str]]:
    """(kind, text, the address in it as it stands on one line; "" for none)"""
    rng = random.Random(SEED)
    out: list[tuple[str, str, str]] = []
    for kind, templates in ADDRESSES.items():
        for template in templates:
            for around in AROUND[:REPEATS]:
                address = template
                while "{n}" in address:
                    address = address.replace("{n}", str(rng.randint(2, 399)), 1)
                out.append((kind, around.replace("{a}", address), address))
                if kind != "english" and around.endswith("185"):  # and once more, broken over two lines
                    cut = rng.randint(4, len(address) - 3)
                    out.append(("two lines", around.replace("{a}", address[:cut] + "\n" + address[cut:]), address))
    return out + [("none", text, "") for text in WITHOUT]


def painted(text: str, addresses: tuple[str, ...]) -> set[int]:
    """The characters that would be painted as an address; `addresses` are the model's."""
    lines = text.split("\n")
    told = address_hits(lines, addresses)
    out: set[int] = set()
    start = 0
    for index, line in enumerate(lines):
        for hit in [*redaction.find(line, ("address",)), *told.get(index, [])]:
            out |= set(range(start + hit.start, start + hit.end))
        start += len(line) + 1
    return out


def main() -> None:
    if not HELPER.is_file():
        sys.exit("the helper is not built: run scripts/setup.sh")
    rows = texts()
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(redaction.find_addresses, [text for _, text, _ in rows]))
    total, rules, both, more = Counter[str](), Counter[str](), Counter[str](), Counter[str]()
    for (kind, text, address), answer in zip(rows, answers):
        total[kind] += 1
        if not address:
            both[kind] += bool(painted(text, answer.found))
            rules[kind] += bool(painted(text, ()))
            if "--show" in sys.argv and answer.found:
                print("painted without an address:", answer.found, file=sys.stderr)
            continue
        first = text.index(address[:4])
        broken = "\n" in text[first:first + len(address)]
        span = {i for i in range(first, first + len(address) + broken) if text[i] not in "\n "}
        rules[kind] += span <= painted(text, ())
        covered = painted(text, answer.found)
        both[kind] += span <= covered
        more[kind] += len({i for i in covered - span if text[i] not in "\n "}) > 2
        if "--show" in sys.argv and not span <= covered:
            print("missed:", repr(text), answer.found, file=sys.stderr)
    print(f"{'':10} rules  with the model   of")
    for kind, count in total.items():
        if kind != "none":
            print(f"{kind:10} {rules[kind]:5}  {both[kind]:14} {count:4}")
    held = total.total() - total["none"]
    print(f"{'all':10} {rules.total() - rules['none']:5}  {both.total() - both['none']:14} {held:4}")
    print(f"painted in texts that hold no address: rules {rules['none']}, with the model {both['none']}, "
          f"of {total['none']}")
    print(f"more than the address painted: {more.total()}; not answered: {sum(not a.complete for a in answers)}")


if __name__ == "__main__":
    main()
