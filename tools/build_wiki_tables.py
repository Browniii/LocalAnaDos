"""Build data/wiki/scout_tables.json from the AnotherEidos R wiki export in data/wiki/.

Inputs (collected from https://anothereidos.wikioasis.org through its MediaWiki API):
  banners.json     every character pickup banner 1..291 (pickups, dates, name, event) + Eidoi banners + pool categories
  characters.json  each wiki character page: title, rarity, class, availability
  eidos.json       each Eidos page: owning character, name, eidos-num (= master_equipments id)
  unit_map.json    wiki page title -> game unit id (matched on name + in-game title, checked on rarity)

Output: data/wiki/scout_tables.json
  pools.{standard,limited,flyers,ether,story,login}  unit ids per scouting pool (wiki categories)
  banners.{N}                                         {pickups:[unit ids], name, start, end, event}
  eidos.{standard, ether_only, banners.{N}}            equipment ids
  rates                                               scouting rates from the wiki (percent)
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = os.path.join(ROOT, "data", "wiki")


def load(name):
    with open(os.path.join(W, name), encoding="utf-8") as f:
        return json.load(f)


def main():
    b = load("banners.json")
    umap = load("unit_map.json")
    eidos = load("eidos.json")
    cats = b["cats"]

    def ids(pages):
        return sorted({umap[p] for p in pages if p in umap})

    pools = {
        "standard": ids(cats.get("Standard Scouting", [])),
        "limited": ids(cats.get("Limited Scouting", [])),
        "flyers": ids(cats.get("Flyers Only", [])),
        "ether": ids(cats.get("Ether Shop Only", [])),
        "story": ids(cats.get("Main Story", [])),
        "login": ids(cats.get("Special Login Event", [])),
    }
    banners = {}
    for x in b["banners"]:
        banners[str(x["n"])] = {
            "pickups": [umap[p] for p in x["picks"] if p in umap],
            "name": re.sub(r"<[^>]+>|''+", "", x.get("name", "")).strip(),
            "start": x.get("start", ""),
            "end": x.get("end", ""),
            "event": x.get("event", ""),
        }
    by_name = {v["name"].strip().lower(): v["num"] for v in eidos.values() if v.get("num")}
    std_eidos = sorted({by_name[t.strip().lower()] for t in cats.get("Standard Eidos Scouting", []) if t.strip().lower() in by_name})
    ether_eidos = sorted({by_name[t.strip().lower()] for t in cats.get("Ether Shop Only (Eidoi)", []) if t.strip().lower() in by_name})
    nums = {k: v["num"] for k, v in eidos.items()}
    eb = {}
    for x in b["eidos_banners"]:
        picks = [nums[w] for w in x.get("wf", []) if nums.get(w)] or [n for n in x.get("picks", []) if n]
        eb[str(x["n"])] = {"pickups": picks, "dur": x.get("dur", "")}
    out = {
        "source": "https://anothereidos.wikioasis.org (Banners, 2022-2026 Banners, Eidoi Banners, Scouting Pool categories)",
        "pools": pools,
        "banners": banners,
        "eidos": {"standard": std_eidos, "ether_only": ether_eidos, "banners": eb},
        "rates": {
            "character": {"6": 2, "5": 10, "4": 50, "3": 38, "pickup_each": 1, "pickup_from": "3"},
            "eidos": {"6": 2, "5": 10, "4": 50, "3": 34, "2": 4},
            "flyer": {"1": 45, "2": 35, "3": 15, "4": 4, "5": 0.9, "6": 0.1},
            "ether_per_dupe": {"6": [6, 10], "5": [5, 10], "4": [4, 10], "3": [4, 5], "2": [4, 1], "1": [4, 1], "0": [4, 1]},
        },
    }
    with open(os.path.join(W, "scout_tables.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print({k: len(v) for k, v in pools.items()}, "banners", len(banners), "eidos std", len(std_eidos), "eidos banners", len(eb))


if __name__ == "__main__":
    main()
