"""Render the results tables in README.md and docs/evaluation.md from assets/*.json (no hand-copied numbers)."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REAL = ROOT / "assets" / "evaluation-real.json"
LATENCY = ROOT / "assets" / "latency.json"
NAMES = {
    "classical-crop-v1": "Classical crop baseline",
    "cnn-mobilenetv3-v1": "CNN crop classifier (MobileNetV3)",
    "detector-yolox-v1": "Vehicle detector (YOLOX-s), tuned",
    "detector-yolox-v1-untuned": "Vehicle detector (YOLOX-s), untuned",
}


def pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def pair(value: float, interval: list[float]) -> str:
    return f"{pct(value)} ({pct(interval[0])}–{pct(interval[1])})"


def fraction(count: int, denominator: int) -> str:
    return f"{pct(count / max(1, denominator))} ({count:,}/{denominator:,})"


def table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + " --- |" * len(headers)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def readme_table(real: dict, latency: dict | None) -> str:
    rows = []
    for model, data in real["models"].items():
        o, h = data["overall"], data["crossLot"]
        ms = latency["models"].get(model.replace("-untuned", ""), {}).get("all") if latency else None
        rows.append([
            NAMES[model], pair(o["f1"], o["intervals"]["f1"]), pair(h["f1"], h["intervals"]["f1"]),
            fraction(h["falseVacancyCount"], h["trueOccupiedCount"]),
            f"{ms['p50Ms']} / {ms['p95Ms']}" if ms else "not measured",
        ])
    return table(["Model", "F1, all test days", "F1, held-out lot", "Occupied bays called free, held-out lot",
                  "CPU ms per image, p50 / p95"], rows)


def facts_table(real: dict) -> str:
    rows = []
    for lot, f in real["splits"]["lots"].items():
        held = "held out" if lot not in real["splits"]["trainLots"] else "in training lots"
        weather = ", ".join(f"{w} {v['images']:,} img / {v['days']} d" for w, v in f["weather"].items())
        rows.append([lot, held, f"{f['images']:,}", str(f["days"]), f"{f['bays']:,}", weather])
    return table(["Lot", "Role", "Images", "Days", "Bays", "Weather (images / days)"], rows)


def view_table(real: dict, key: str) -> str:
    rows = []
    for model, data in real["models"].items():
        v = data[key]
        if not v:
            continue
        i = v["intervals"]
        rows.append([
            NAMES[model], f"{v['images']:,} / {v['days']}", f"{v['baysTotal']:,}", pair(v["precision"], i["precision"]),
            pair(v["recall"], i["recall"]), pair(v["f1"], i["f1"]),
            f"{fraction(v['falseVacancyCount'], v['trueOccupiedCount'])}, CI {pct(i['falseVacancyRate'][0])}–"
            f"{pct(i['falseVacancyRate'][1])}",
            fraction(v["unknownCount"], v["baysTotal"]),
        ])
    return table(["Model", "Images / days", "Bays", "Precision", "Recall", "F1", "Occupied bays called free",
                  "Unknown"], rows)


def weather_table(real: dict, key: str) -> str:
    rows = []
    for model, data in real["models"].items():
        for weather, v in data[key].items():
            rows.append([NAMES[model], weather, f"{v['images']:,} / {v['days']}", f"{v['trueOccupiedCount']:,}",
                         pair(v["f1"], v["intervals"]["f1"]),
                         fraction(v["falseVacancyCount"], v["trueOccupiedCount"])])
    return table(["Model", "Weather", "Images / days", "Occupied bays", "F1", "Occupied bays called free"], rows)


def sample_table(real: dict) -> str:
    rows = [[NAMES[m], f"{d['originalSample']['images']}", f"{d['originalSample']['f1'] * 100:.2f}%"]
            for m, d in real["models"].items() if d.get("originalSample")]
    return table(["Model", "Images", "F1 (no interval; 25 images per lot and weather)"], rows)


def latency_table(latency: dict) -> str:
    rows = []
    for model, data in latency["models"].items():
        for scope, s in (("both lots", data["all"]), *data["byLot"].items()):
            rows.append([NAMES.get(model, model), scope, str(s["images"]), str(s["medianBays"]),
                         f"{s['p50Ms']} / {s['p95Ms']}", f"{s['msPerBay']}"])
    return table(["Model", "Images from", "Images", "Median bays", "ms per image, p50 / p95", "ms per bay"], rows)


def generated(real: dict, latency: dict | None) -> str:
    parts = [
        "### Data behind the numbers\n\n" + facts_table(real),
        "### All test days pooled\n\n" + view_table(real, "overall"),
        "### Held-out lot (never seen in training)\n\n" + view_table(real, "crossLot"),
        "### Training lots, held-out days\n\n" + view_table(real, "inDomain"),
        "### By weather, all test days\n\n" + weather_table(real, "byWeather"),
        "### By weather, held-out lot only\n\n" + weather_table(real, "heldOutByWeather"),
        "### The earlier 225-image sample\n\n" + sample_table(real),
    ]
    if latency:
        parts.append("### Latency on a fixed workload\n\n" + latency_table(latency))
    return "\n\n".join(parts)


def replace_block(path: Path, name: str, body: str) -> None:
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(rf"(<!-- {name}:start -->\n).*?(\n<!-- {name}:end -->)", re.S)
    if not pattern.search(text):
        raise SystemExit(f"{path.name}: missing {name} markers")
    path.write_text(pattern.sub(lambda m: m.group(1) + body + m.group(2), text), encoding="utf-8", newline="\n")


def main() -> None:
    real = json.loads(REAL.read_text(encoding="utf-8"))
    latency = json.loads(LATENCY.read_text(encoding="utf-8")) if LATENCY.is_file() else None
    replace_block(ROOT / "docs" / "evaluation.md", "results", generated(real, latency))
    replace_block(ROOT / "README.md", "results", readme_table(real, latency))


if __name__ == "__main__":
    main()
