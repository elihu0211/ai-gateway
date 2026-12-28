"""Characters found, reading order and time of scanned pages whose exact text is known, read by a running service.

    uv run --project services/ocr python services/ocr/comparison/scans.py --truth truth/ scan.pdf [more.pdf]

`truth/` holds one file a page, 1.txt, 2.txt, ... . Each PDF is read twice, the two ways callers do it: whole, with
POST /v1/ocr (`file`), and page by page as an image with character boxes, with POST /v1/chat/completions (`chat`).
Spaces, line breaks and full or half width do not count.

recall: characters of the truth that are anywhere in the answer. order: those that are there in the order of the
truth (longest common subsequence). precision: characters of the answer that are in the truth.
"""
from __future__ import annotations

import argparse
import base64
import collections
import io
import json
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from documents.render import PageRef, render  # noqa: E402

LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def squash(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def common(a: str, b: str) -> int:
    """Length of the longest common subsequence (Hyyrö's bit vectors)."""
    masks: dict[str, int] = collections.defaultdict(int)
    for i, c in enumerate(a):
        masks[c] |= 1 << i
    full = (1 << len(a)) - 1
    row = full
    for c in b:
        held = row & masks.get(c, 0)
        row = ((row + held) | (row - held)) & full
    return len(a) - row.bit_count()


def score(truth: str, read: str) -> dict[str, int]:
    truth, read = squash(truth), squash(read)
    found = sum((collections.Counter(truth) & collections.Counter(read)).values())
    return {"truth": len(truth), "read": len(read), "found": found, "ordered": common(truth, read)}


def post(url: str, body: dict) -> dict:
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with LOCAL.open(request, timeout=600) as answer:
        return json.load(answer)


def whole(url: str, pdf: Path, model: str, task: str, dpi: int) -> list[str]:
    uri = "data:application/pdf;base64," + base64.b64encode(pdf.read_bytes()).decode()
    body = post(url + "/v1/ocr", {"file": uri, "model": model, "task": task, "dpi": dpi})
    return [page["text"] for page in body["pages"]]


def by_page(url: str, pdf: Path, pages: int, model: str, dpi: int, banned: str) -> list[str]:
    texts = []
    for number in range(1, pages + 1):
        image = io.BytesIO()
        render(PageRef(str(pdf), "application/pdf", number, dpi), 50_000_000).save(image, "PNG")
        uri = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()
        body = post(url + "/v1/chat/completions", {
            "model": model, "char_boxes": True, "banned_chars": banned, "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri}}]}]})
        texts.append(json.loads(body["choices"][0]["message"]["content"])["text"])
    return texts


def report(name: str, truth: list[str], texts: list[str], seconds: float, dump: Path | None) -> dict:
    rows = [score(t, r) for t, r in zip(truth, texts, strict=True)]
    total = {key: sum(row[key] for row in rows) for key in rows[0]}
    recall = [row["found"] / row["truth"] for row in rows]
    order = [row["ordered"] / row["truth"] for row in rows]
    out = {"recall": total["found"] / total["truth"], "recall_min": min(recall),
           "order": total["ordered"] / total["truth"], "order_min": min(order),
           "precision": total["found"] / max(1, total["read"]), "seconds": seconds, "order_by_page": order}
    print(f"{name:28} recall {out['recall']:7.2%} (min {min(recall):6.1%} p{recall.index(min(recall)) + 1})  "
          f"order {out['order']:6.1%} (min {min(order):6.1%} p{order.index(min(order)) + 1})  "
          f"precision {out['precision']:6.1%}  {seconds:5.1f} s")
    if dump:
        dump.mkdir(parents=True, exist_ok=True)
        for number, text in enumerate(texts, 1):
            (dump / f"{name.replace('/', '-')}-{number}.txt").write_text(text)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pdf", nargs="+", type=Path)
    parser.add_argument("--truth", type=Path, required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8001")
    parser.add_argument("--model", default="pp-ocr")
    parser.add_argument("--task", default="text", help="of the whole file: text or markdown")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--banned", type=Path, help="characters the chat path asks the service not to write")
    parser.add_argument("--dump", type=Path, help="write what was read, a file a page")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    truth = [(args.truth / f"{n}.txt").read_text() for n in range(1, len(list(args.truth.glob("*.txt"))) + 1)]
    banned = "".join(args.banned.read_text().split()) if args.banned else ""
    results = {}
    for pdf in args.pdf:
        for way in ("file", "chat"):
            started = time.perf_counter()
            texts = (whole(args.url, pdf, args.model, args.task, args.dpi) if way == "file"
                     else by_page(args.url, pdf, len(truth), args.model, args.dpi, banned))
            results[f"{pdf.stem}/{way}"] = report(f"{pdf.stem}/{way}", truth, texts,
                                                  time.perf_counter() - started, args.dump)
    if args.json:
        args.json.write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
