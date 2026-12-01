import json
from pathlib import Path

src = Path("import_data/india 13,15,17/india_afghanistan_t20i_2026_series (1).json")
out = Path("import_data/india_afghanistan_2026")
out.mkdir(parents=True, exist_ok=True)

with open(src, "r", encoding="utf-8") as f:
    data = json.load(f)

matches = data.get("matches", [])

print(f"Found {len(matches)} matches")

for i, match in enumerate(matches, 1):
    info = match.get("info", {})
    dates = info.get("dates", [])
    date = dates[0] if dates else f"match_{i}"

    filename = f"afghanistan_india_t20i_2026_{date}.json"

    with open(out / filename, "w", encoding="utf-8") as f:
        json.dump(match, f, indent=2, ensure_ascii=False)

    print(f"Created: {filename}")

print("Done.")
