#!/usr/bin/env python3
"""Wardrobe gap analysis prototype for Wardrowbe (mediahub-issues #124).

    gap_analysis.py EMAIL_OR_NONE [-o report.html]

Reads the closet from Wardrowbe's database on r9 (read-only), counts wearable top+bottom pairs, and ranks the single
purchase that would add the most. The counting is plain rules; the local model only words the advice.
The report holds personal photos: never commit it.
"""
import argparse, base64, html, json, subprocess, sys, urllib.request

R9 = "192.168.0.22"
OLLAMA = "http://100.121.244.45:11434/v1/chat/completions"
MODEL = "gemma4:12b"
UPLOADS = "/srv/docker/wardrowbe/uploads"

TOPS = {"t-shirt", "shirt", "sweater", "sweatshirt", "hoodie", "polo", "tank-top", "top", "blouse"}
BOTTOMS = {"jeans", "pants", "shorts", "skirt", "chinos", "trousers"}
SHOES = {"shoes", "sneakers", "boots", "sandals", "loafers"}
OUTER = {"jacket", "coat", "blazer"}
NEUTRALS = {"black", "white", "gray", "grey", "navy", "blue", "beige", "tan", "khaki", "brown", "cream", "charcoal"}
FORMALITY = ["very-casual", "casual", "smart-casual", "business-casual", "formal"]
# Generic things one could buy: (type, color, formality)
CANDIDATES = [(t, c, f) for t, f in (("t-shirt", "very-casual"), ("polo", "casual"), ("shirt", "smart-casual"),
                                     ("sweater", "smart-casual"), ("jeans", "casual"), ("pants", "smart-casual"),
                                     ("shorts", "casual"))
              for c in ("black", "white", "navy", "beige", "olive")]


def slot(item):
    for name, kinds in (("top", TOPS), ("bottom", BOTTOMS), ("shoes", SHOES), ("outer", OUTER)):
        if item.get("type") in kinds or item.get("subtype") in kinds:
            return name
    return None


def pairs(top, bottom):
    """True when the two can be worn together."""
    a, b = top.get("primary_color"), bottom.get("primary_color")
    if a not in NEUTRALS and b not in NEUTRALS and a != b:
        return False
    solid = (None, "", "solid")
    if top.get("pattern") not in solid and bottom.get("pattern") not in solid:
        return False
    fa, fb = top.get("formality"), bottom.get("formality")
    if fa in FORMALITY and fb in FORMALITY and abs(FORMALITY.index(fa) - FORMALITY.index(fb)) > 1:
        return False
    sa, sb = set(top.get("season") or []), set(bottom.get("season") or [])
    return not (sa and sb) or bool(sa & sb)


def analyse(items):
    by = {s: [i for i in items if slot(i) == s] for s in ("top", "bottom", "shoes", "outer")}
    outfits = [(t, b) for t in by["top"] for b in by["bottom"] if pairs(t, b)]
    used = {i["id"] for pair in outfits for i in pair}
    ranked = []
    for kind, color, formality in CANDIDATES:
        new = {"type": kind, "primary_color": color, "formality": formality, "pattern": "solid", "season": []}
        other = by["bottom"] if slot(new) == "top" else by["top"]
        gain = sum(pairs(new, o) if slot(new) == "top" else pairs(o, new) for o in other)
        unlocks = sum(1 for o in other if o["id"] not in used
                      and (pairs(new, o) if slot(new) == "top" else pairs(o, new)))
        if gain:
            ranked.append({"item": f"{color} {kind}", "type": kind, "adds": gain, "rescues": unlocks})
    ranked.sort(key=lambda r: (-r["rescues"], -r["adds"]))
    best, seen = [], set()
    for r in ranked:  # one suggestion per garment type, so the list is not five colors of one thing
        if r["type"] not in seen:
            seen.add(r["type"])
            best.append(r)
    return {"counts": {s: len(v) for s, v in by.items()}, "outfits": outfits,
            "orphans": [i for i in by["top"] + by["bottom"] if i["id"] not in used],
            "missing": [s for s in ("shoes", "outer") if not by[s]], "best": best[:3],
            "skipped": [i for i in items if slot(i) is None]}


def label(i):
    return " ".join(x for x in (i.get("primary_color"), i.get("subtype") or i.get("type")) if x)


def ssh(cmd):
    return subprocess.run(["ssh", R9, cmd], check=True, capture_output=True).stdout


def load(email):
    where = "not i.is_archived and i.status='ready'"
    if email:
        where += " and u.email='%s'" % email.replace("'", "")
    sql = ("select coalesce(json_agg(x),'[]') from (select i.id,i.user_id,i.type,i.subtype,i.primary_color,i.pattern,"
           "i.formality,i.season,i.thumbnail_path from clothing_items i join users u on u.id=i.user_id "
           f"where {where} order by i.created_at) x")
    items = json.loads(subprocess.run(["ssh", R9, "docker exec -i wardrowbe-postgres psql -U wardrobe -d wardrobe -tA"],
                                      input=sql.encode(), check=True, capture_output=True).stdout)
    if len({i["user_id"] for i in items}) > 1:
        sys.exit("more than one person has clothes: pass the email of the closet to analyse")
    return items


def advice(result):
    facts = {"item_counts": result["counts"], "wearable_top_bottom_pairs": len(result["outfits"]),
             "pieces_that_pair_with_nothing": [label(i) for i in result["orphans"]],
             "categories_with_nothing": result["missing"],
             "best_single_purchases": [{"item": b["item"], "new_pairs": b["adds"]} for b in result["best"]]}
    body = {"model": MODEL, "reasoning_effort": "none", "messages": [
        {"role": "system", "content": "You advise on a wardrobe. Use only the facts given. Do not invent items or "
                                      "numbers. Under 90 words, plain friendly prose, no lists or markdown."},
        {"role": "user", "content": json.dumps(facts)}]}
    req = urllib.request.Request(OLLAMA, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)["choices"][0]["message"]["content"].strip()


def img(i):
    if not i.get("thumbnail_path"):
        return ""
    data = base64.b64encode(ssh(f"cat '{UPLOADS}/{i['thumbnail_path']}'")).decode()
    return f'<figure><img src="data:image/jpeg;base64,{data}"><figcaption>{html.escape(label(i))}</figcaption></figure>'


def render(result, words):
    pics = {}
    pic = lambda i: pics.setdefault(i["id"], img(i))
    e = html.escape
    c = result["counts"]
    out = ['<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           '<title>Wardrobe gaps</title><style>body{font:16px system-ui;max-width:640px;margin:0 auto;padding:16px}'
           '.row{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px}figure{margin:0;width:104px;font-size:12px}'
           'img{width:104px;height:104px;object-fit:cover;border-radius:8px}li{margin:6px 0}</style>',
           f"<h1>Wardrobe gaps</h1><p>{c['top']} tops, {c['bottom']} bottoms, {c['shoes']} shoes, {c['outer']} outer "
           f"layers. <b>{len(result['outfits'])}</b> top + bottom pairs work.</p><h2>Advice</h2><p>{e(words)}</p>"
           "<h2>Buy next</h2><ol>"]
    out += [f"<li><b>{e(b['item'])}</b>: {b['adds']} new pairs</li>" for b in result["best"]]
    out.append("</ol>")
    if result["missing"]:
        out.append(f"<p>Nothing yet in: {e(', '.join(result['missing']))}.</p>")
    out.append("<h2>Pairs with nothing</h2><div class=row>" +
               ("".join(pic(i) for i in result["orphans"]) or "None.") + "</div><h2>Working pairs</h2>")
    out += [f"<div class=row>{pic(t)}{pic(b)}</div>" for t, b in result["outfits"]]
    return "".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("email", nargs="?", default="")
    ap.add_argument("-o", "--out", default="wardrobe-gaps.html")
    a = ap.parse_args()
    res = analyse(load(a.email))
    words = advice(res)
    with open(a.out, "w") as f:
        f.write(render(res, words))
    print(json.dumps({"counts": res["counts"], "pairs": [[label(t), label(b)] for t, b in res["outfits"]],
                      "orphans": [label(i) for i in res["orphans"]], "best": res["best"],
                      "skipped": len(res["skipped"]), "advice": words}, indent=1))
