#!/usr/bin/env python3
"""
CW3 catalog benchmark: black-box HTTP latency + completeness probe.

Works against Scenario A or B (identical REST contract), so the numbers are
directly comparable.  Produces:
  <label>_results.csv     long-format raw results
  <label>_latency.md      markdown table (p50 ms per operation vs catalog size)
  <label>_complete.md     completeness table (items returned vs expected)
  <label>_latency.png     log-log chart (needs matplotlib)

Setup:
  pip install requests matplotlib
  Start the service with an EMPTY catalog (A: delete ./data/catalog.json;
  B: docker compose down -v && docker compose up).

Run:
  python catalog_bench.py run --label B --base http://localhost:8080 \
         --sizes 1000 5000 10000 25000
  python catalog_bench.py run --label A ...            (same command, other service)
  python catalog_bench.py compare A_results.csv B_results.csv   (side-by-side table + chart)

Notes
  * Numbers include HTTP + JSON + Spring overhead (unlike repository-only timings),
    so compare A vs B with THIS script, not against internal microbenchmarks.
  * Seeding is via POST, which is itself a measurement ('post_seeding').  Scenario A
    rewrites the whole file per POST, so seeding is O(n^2): keep sizes small for A
    (e.g. 1000 5000 10000) or it will take a very long time.  That slowness is a finding.
  * Scenario B checks SKU uniqueness with a table scan on every POST.  If you want to
    isolate the read path, disable uniqueness in the service config (check the env var /
    property name in application.yml or docker-compose.yml) and say so in your report.
"""
import argparse, csv, json, random, statistics, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

import requests

CATS = ["Books", "Accessories", "Electronics", "Stationery", "Clothing"]
OPS = ["get_by_id", "get_raw", "filter_category", "filter_category_price",
       "filter_price_only", "post_at_size", "get_by_id_during_writes", "post_seeding"]


# ----------------------------------------------------------------- data model
def item_body(i):
    """Deterministic item i, so expected result counts can be computed locally."""
    return {
        "sku": f"SKU-{i}",
        "name": f"Product {i}",
        "category": CATS[i % 5],
        "price": 5 + (i % 100) + 0.5,          # 5.5 .. 104.5
        "stockQuantity": 0 if i % 7 == 0 else 10,
        "attributes": {"author": f"A{i}", "format": "paperback"},
    }


def expected_broad(n):                 # category=Books
    return sum(1 for i in range(n) if i % 5 == 0)


def expected_cat_price(n):             # Books, 10<=price<=12, inStock=true
    return sum(1 for i in range(n) if i % 5 == 0 and 10 <= 5 + (i % 100) + 0.5 <= 12 and i % 7 != 0)


def expected_price_only(n):            # 10<=price<=12, any category, any stock
    return sum(1 for i in range(n) if 10 <= 5 + (i % 100) + 0.5 <= 12)


# ------------------------------------------------------------------- helpers
def pct(vals, p):
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def timed(fn):
    t = time.perf_counter()
    r = fn()
    return (time.perf_counter() - t) * 1000.0, r


def summarize(samples):
    return dict(p50=pct(samples, 50), p95=pct(samples, 95), p99=pct(samples, 99),
                mean=statistics.fmean(samples), n=len(samples))


# --------------------------------------------------------------------- run
def run(args):
    base = args.base.rstrip("/")
    s = requests.Session()
    ids = {}                           # index -> itemId (sample of seeded items)
    rows = []
    seeded = 0
    probe_counter = [0]

    def post(body):
        r = s.post(f"{base}/catalog/items", json=body, timeout=60)
        r.raise_for_status() if r.status_code != 409 else None
        return r

    def add(op, size, samples, returned="", expected=""):
        st = summarize(samples)
        complete = "" if returned == "" else (returned == expected)
        rows.append(dict(items=size, op=op, p50_ms=round(st["p50"], 3), p95_ms=round(st["p95"], 3),
                         p99_ms=round(st["p99"], 3), mean_ms=round(st["mean"], 3), samples=st["n"],
                         returned=returned, expected=expected, complete=complete))
        print(f"  {op:26s} p50={st['p50']:9.2f} ms  p99={st['p99']:9.2f} ms"
              + ("" if returned == "" else f"  returned={returned}/{expected}"
                 + ("" if complete else "   <-- INCOMPLETE")))

    for target in args.sizes:
        print(f"\n== growing catalog {seeded} -> {target}")
        # ---- seed (also a measurement)
        seed_lat = []
        lock = threading.Lock()

        def seed_one(i):
            t = time.perf_counter()
            r = post(item_body(i))
            ms = (time.perf_counter() - t) * 1000
            with lock:
                seed_lat.append(ms)
                if i % max(1, target // 500) == 0 and r.status_code == 201:
                    ids[i] = r.json()["itemId"]
            return r.status_code

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            codes = list(ex.map(seed_one, range(seeded, target)))
        dt = time.perf_counter() - t0
        bad = [c for c in codes if c not in (201, 409)]
        if bad:
            sys.exit(f"seeding failed, status codes seen: {set(bad)}")
        if seed_lat:
            add("post_seeding", target, seed_lat)
            print(f"  seeding throughput: {len(seed_lat)/dt:.1f} items/s with {args.workers} workers")
        seeded = target
        time.sleep(1)

        sample_ids = list(ids.values())
        if not sample_ids:
            sys.exit("no ids captured; was the catalog empty before the run?")

        # ---- warmup
        for _ in range(args.warmup):
            s.get(f"{base}/catalog/items/{random.choice(sample_ids)}", timeout=60)
            s.get(f"{base}/catalog/items", params={"category": "Books", "minPrice": 10, "maxPrice": 12}, timeout=60)

        # ---- single-item reads
        add("get_by_id", target, [timed(lambda: s.get(f"{base}/catalog/items/{random.choice(sample_ids)}", timeout=60))[0]
                                  for _ in range(args.reps)])
        add("get_raw", target, [timed(lambda: s.get(f"{base}/catalog/items/{random.choice(sample_ids)}/raw", timeout=60))[0]
                                for _ in range(args.reps)])

        # ---- filters, with completeness check (catches silent truncation)
        def filt(params, exp, op):
            lat, got = [], None
            for _ in range(max(5, args.reps // 3)):
                ms, r = timed(lambda: s.get(f"{base}/catalog/items", params=params, timeout=120))
                r.raise_for_status()
                lat.append(ms)
                got = len(r.json())
            add(op, target, lat, got, exp)

        filt({"category": "Books"}, expected_broad(target), "filter_category")
        filt({"category": "Books", "minPrice": 10, "maxPrice": 12, "inStock": "true"},
             expected_cat_price(target), "filter_category_price")
        filt({"minPrice": 10, "maxPrice": 12}, expected_price_only(target), "filter_price_only")

        # ---- write latency at this size (category 'Probe' keeps expected counts valid)
        def probe_post():
            probe_counter[0] += 1
            n = probe_counter[0]
            b = item_body(10_000_000 + n); b["category"] = "Probe"; b["price"] = 999.5; b["sku"] = f"PROBE-{target}-{n}"  # out of every filter range
            return post(b)
        add("post_at_size", target, [timed(probe_post)[0] for _ in range(max(5, args.reps // 3))])

        # ---- read latency while a writer hammers POST
        stop = threading.Event()

        def writer():
            while not stop.is_set():
                try:
                    probe_post()
                except Exception:
                    pass
        th = threading.Thread(target=writer, daemon=True); th.start()
        time.sleep(0.5)
        lat = []
        for _ in range(args.reps * 2):
            lat.append(timed(lambda: s.get(f"{base}/catalog/items/{random.choice(sample_ids)}", timeout=120))[0])
            time.sleep(0.005)
        stop.set(); th.join(timeout=30)
        add("get_by_id_during_writes", target, lat)

    # ---- correctness probes (cheap, once)
    print("\n== contract probes")
    probes = []
    r = s.post(f"{base}/catalog/items", json={**item_body(20_000_001), "sku": "CASE-1", "category": "Books"}, timeout=60)
    if r.status_code == 201:
        iid = r.json()["itemId"]
        g = s.get(f"{base}/catalog/items/{iid}", timeout=60).json()
        probes.append(("GET /{id} returns 'attributes'", "attributes" in g and bool(g["attributes"])))
        low = s.get(f"{base}/catalog/items", params={"category": "books"}, timeout=120).json()
        probes.append(("category filter is case-insensitive ('books' finds Books)", len(low) > 0))
        dup = s.post(f"{base}/catalog/items", json={**item_body(20_000_002), "sku": "case-1"}, timeout=60)
        probes.append(("SKU uniqueness is case-insensitive ('case-1' vs 'CASE-1' -> 409)", dup.status_code == 409))
        pad = s.post(f"{base}/catalog/items", json={**item_body(20_000_003), "sku": " CASE-1 "}, timeout=60)
        probes.append(("padded SKU ' CASE-1 ' rejected (409)", pad.status_code == 409))
    for name, ok in probes:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")

    with open(f"{args.label}_results.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    with open(f"{args.label}_probes.md", "w") as f:
        f.write("| Probe | Result |\n|---|---|\n" + "\n".join(f"| {n} | {'PASS' if ok else 'FAIL'} |" for n, ok in probes) + "\n")
    report([args.label], {args.label: rows})


# ------------------------------------------------------------- tables/charts
def load(path):
    with open(path) as f:
        return [dict(r, items=int(r["items"]), p50_ms=float(r["p50_ms"]), p99_ms=float(r["p99_ms"]))
                for r in csv.DictReader(f)]


def md_table(header, body):
    return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] +
                     ["| " + " | ".join(map(str, r)) + " |" for r in body])


def report(labels, data):
    sizes = sorted({r["items"] for rs in data.values() for r in rs})
    # latency table: rows = op, columns = size (per label)
    hdr = ["Operation (p50 ms)"] + [f"{l} @{n:,}" for n in sizes for l in labels]
    body = []
    for op in OPS:
        row = [op]
        for n in sizes:
            for l in labels:
                m = [r for r in data[l] if r["op"] == op and r["items"] == n]
                row.append(f"{m[0]['p50_ms']:.2f}" if m else "-")
        body.append(row)
    lat_md = md_table(hdr, body)

    # completeness table
    hdr2 = ["Filter"] + [f"{l} @{n:,}" for n in sizes for l in labels]
    body2 = []
    for op in ("filter_category", "filter_category_price", "filter_price_only"):
        row = [op]
        for n in sizes:
            for l in labels:
                m = [r for r in data[l] if r["op"] == op and r["items"] == n]
                row.append("-" if not m else f"{m[0]['returned']}/{m[0]['expected']}" + ("" if m[0]["complete"] in (True, "True") else " INCOMPLETE"))
        body2.append(row)
    comp_md = md_table(hdr2, body2)

    tag = "_vs_".join(labels)
    open(f"{tag}_latency.md", "w").write(lat_md + "\n")
    open(f"{tag}_complete.md", "w").write(comp_md + "\n")
    print("\n" + lat_md + "\n\n" + comp_md)

    try:
        import matplotlib; matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("\n(matplotlib not installed: skipping chart)"); return
    charts = [("get_by_id", "Single lookup"), ("filter_category", "Broad category filter"),
              ("filter_price_only", "Price-only filter (no category)"), ("post_at_size", "POST at size"),
              ("get_by_id_during_writes", "Lookup while writes run (p50 solid / p99 dashed)")]
    fig, axes = plt.subplots(1, len(charts), figsize=(4.2 * len(charts), 4.6), sharex=True)
    colors = ["#2980b9", "#e67e22", "#27ae60", "#8e44ad"]
    for ax, (op, title) in zip(axes, charts):
        for c, l in zip(colors, labels):
            pts = sorted([(r["items"], r["p50_ms"], r["p99_ms"]) for r in data[l] if r["op"] == op])
            if not pts: continue
            ax.plot([p[0] for p in pts], [p[1] for p in pts], marker="o", color=c, label=f"{l} p50")
            if op == "get_by_id_during_writes":
                ax.plot([p[0] for p in pts], [p[2] for p in pts], marker="x", ls="--", color=c, label=f"{l} p99")
        ax.set_xscale("log"); ax.set_yscale("log"); ax.set_title(title, fontsize=9, fontweight="bold")
        ax.set_xlabel("Catalog size (items)"); ax.grid(True, which="both", alpha=.3); ax.legend(fontsize=7)
    axes[0].set_ylabel("HTTP round-trip latency (ms, log)")
    fig.suptitle("End-to-end HTTP latency vs catalog size", fontweight="bold")
    plt.tight_layout(); plt.savefig(f"{tag}_latency.png", dpi=170)
    print(f"\nwrote {tag}_latency.png, {tag}_latency.md, {tag}_complete.md")


def compare(args):
    data, labels = {}, []
    for p in args.csvs:
        label = p.split("_results")[0].split("/")[-1]
        labels.append(label); data[label] = load(p)
    report(labels, data)


# ---------------------------------------------------------------------- cli
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.set_defaults(fn=run)
    r.add_argument("--label", required=True, help="e.g. A or B (used in file names)")
    r.add_argument("--base", default="http://localhost:8080")
    r.add_argument("--sizes", type=int, nargs="+", default=[1000, 5000, 10000, 25000])
    r.add_argument("--reps", type=int, default=60, help="samples per read operation")
    r.add_argument("--warmup", type=int, default=10)
    r.add_argument("--workers", type=int, default=4, help="parallel POSTs while seeding")
    c = sub.add_parser("compare"); c.set_defaults(fn=compare)
    c.add_argument("csvs", nargs="+", help="e.g. A_results.csv B_results.csv")
    a = ap.parse_args(); a.fn(a)
