"""Isolated, opt-in Playwright measurements for the defense."""
import argparse
import csv
import hashlib
import json
import os
import platform
import re
import socket
import sqlite3
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from src.batch import run_batch
from src.extraction.schemas import AnalysisResult, CompetitorOffer, OfferChange
from src.ingestion.browser_fetcher import fetch_page_browser
from src.observability.trace import active, atomic_json, digest
from src.storage.sqlite import get_latest_snapshot, init_db


def product(url, name):
    return dict(url=url, product_description=name,
                significance_criteria=["Изменение цены на 5% и более", "Изменение наличия"])


def public_products(path, pilot):
    path = path or Path("docs/defense/live_products.json")
    items = json.loads(path.read_text(encoding="utf-8-sig"))
    if pilot:
        items = items[:2]
    if not 2 <= len(items) <= 20 or len({i["url"] for i in items}) != len(items):
        raise ValueError("Expected 2–20 distinct URLs")
    for item in items:
        u = urlsplit(item["url"])
        if (u.scheme != "https" or not u.hostname or u.username is not None or u.query or u.fragment
                or not item["product_description"] or not item["significance_criteria"]):
            raise ValueError("Only plain public HTTPS product URLs and complete criteria")
    return items


class FixedAnalyzer:
    """Deterministic control only for our local HTTP test page."""
    def analyze(self, request):
        price = int(re.search(r"Price: (\d+) RUB", request.page_text)[1])
        old = request.previous_snapshot
        changes = []
        if old and old.price != price:
            changes.append(OfferChange(field="price", old_value=str(old.price),
                                       new_value=str(price), explanation="Controlled change"))
        return AnalysisResult(status="initialized" if not old else
                              ("significant" if changes else "insignificant"),
                              current_snapshot=CompetitorOffer(source_url=request.source_url,
                                                               price=price, currency="RUB"),
                              changes=changes, explanation="Controlled input")


def card(price):
    return (f"<html><title>Desktop lamp</title><body>Price: {price} RUB. "
            "A desktop lamp for the study with a white shade, adjustable arm and a metal base. "
            "In stock. Free delivery. Warranty: one year.</body></html>")


@contextmanager
def stand():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state = self.server.state if self.path == "/target" else "ok"
            if state == "timeout":
                time.sleep(6)
                self.close_connection = True
                return
            body = ("<title>Access denied</title>" if state == "blocked"
                    else card(920 if state == "recovery" else 1000)).encode()
            self.send_response(503 if state == "http503" else 200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.state = "ok"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def snapshot(db, url):
    with closing(sqlite3.connect(db)) as con:
        count, last = con.execute("SELECT count(*), max(id) FROM snapshots WHERE source_url=?",
                                  (url,)).fetchone()
    old = get_latest_snapshot(url, db_path=db)
    return dict(count=count, last=last, sha256=digest(old.model_dump(mode="json")) if old else None)


def observe(trace):
    spans = trace["spans"]
    groups = defaultdict(list)
    for s in spans:
        if s["status"] != "skipped":
            groups[s["name"]].append(s)
    fetch = groups["fetch"][0]["outputs"]
    failed = next((s for s in reversed(spans) if s["status"] == "error"), {})
    read = groups["sqlite.read"]
    decision = groups["decision"]
    attempts = groups["llm.attempt"]
    error = trace.get("error_type")
    status = fetch.get("http_status")
    cause = None
    if error:
        cause = (f"http{status}" if status and status >= 400 else
                 "blocked" if failed.get("outputs", {}).get("reason", "").startswith("Blocked page") else
                 "timeout" if failed.get("name") == "fetch" and error == "TimeoutError"
                 and "navigation_ms" in fetch else failed.get("name", "pipeline") + "." + error)
    row = dict(trace_id=trace["trace_id"], batch_id=trace["batch_id"], host=spans[0]["inputs"]["host"],
               url_hash=spans[0]["inputs"]["url_hash"], outcome=trace["outcome"],
               escalated=trace["escalated"], written=trace["state_action"] == "written",
               prior_hit=read[0]["outputs"].get("hit") if read else None,
               prior_hash=read[0]["outputs"].get("snapshot_sha256") if read else None,
               price_change=bool(decision and "price" in decision[0]["outputs"]["fields"]),
               cause=cause, http_status=status, browser=fetch.get("browser"), fetches=len(groups["fetch"]),
               attempts=len(attempts), e2e_ms=trace["duration_ms"],
               over_budget=trace["duration_ms"] > 1000 * trace["timeout_seconds"],
               ttft_ms=next((s["outputs"]["ttft_ms"] for s in attempts
                             if s["outputs"].get("ttft_ms") is not None), None))
    for key in ("fetch", "validate", "parse", "sqlite.read", "sqlite.write", "llm.attempt",
                "analyze", "retry.backoff"):
        row[key.replace(".", "_") + "_ms"] = (sum(s["duration_ms"] for s in groups[key])
                                              if groups[key] else None)
    return row


def quantiles(values):
    data = sorted(x for x in values if x is not None)
    def q(p):
        k = p * (len(data) - 1)
        i = int(k)
        return data[i] + (data[min(i + 1, len(data) - 1)] - data[i]) * (k - i)
    return dict(n=len(data), missing=len(values)-len(data), p50=q(.5) if data else None,
                p95=q(.95) if data else None, maximum=max(data, default=None))


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups["all"].append(row)
        result = row["cause"] or ("written" if row["written"] else row["outcome"])
        groups[f'{row["phase"]}/{row["role"]}/{result}'].append(row)
    summary = {}
    for key, group in groups.items():
        summary[key] = dict(n=len(group), writes=sum(r["written"] for r in group),
                            write_rate=sum(r["written"] for r in group) / len(group),
                            error_rate=sum(r["outcome"] == "error" for r in group) / len(group),
                            review_rate=sum(r["escalated"] for r in group) / len(group),
                            errors=sum(r["outcome"] == "error" for r in group),
                            escalations=sum(r["escalated"] for r in group),
                            over_budget=sum(r["over_budget"] for r in group),
                            timings={k: quantiles([r[k] for r in group])
                                     for k in group[0] if k.endswith("_ms")})
    return summary


class Experiment:
    def __init__(self, directory, controlled, groq, channel):
        self.directory = directory
        self.controlled = controlled
        self.groq = groq
        self.channel = channel
        self.rows, self.batches, self.checks = [], [], []
        self.not_before = 0.

    def fetch(self, url):
        return fetch_page_browser(url, timeout_seconds=active.get().remaining(),
                                  channel=self.channel, navigation_ms=3000 if self.controlled else 30000)

    def batch(self, products, db, phase, repeat, fault=None):
        # Serialize live requests and pace them outside the individual trace.
        wait = max(0., self.not_before - time.monotonic())
        time.sleep(wait)
        start = time.perf_counter()
        report = run_batch(max_workers=2 if self.controlled else 1, products=products,
                           db_path=db, trace_dir=self.directory / "traces", fetcher=self.fetch,
                           analyzer_factory=None if self.groq else FixedAnalyzer)
        json.dumps(report, ensure_ascii=False)
        elapsed = 1000 * (time.perf_counter() - start)
        if self.groq:
            self.not_before = time.monotonic() + 15
        self.batches.append(dict(batch_id=report["batch_id"], repeat=repeat, phase=phase,
                                 fault=fault, n=report["total"], failed=report["failed"],
                                 report_ms=elapsed, wait_before_ms=wait * 1000))
        rows = []
        for i, result in enumerate(report["results"]):
            path = self.directory / "traces" / (result["trace_id"] + ".json")
            trace = json.loads(path.read_text(encoding="utf-8"))
            row = observe(trace)
            role = ("target" if i == 0 else "neighbor") if self.controlled else "public"
            if not self.controlled:
                phase = {True: "comparison", False: "first", None: "before_read"}[row["prior_hit"]]
            row.update(phase=phase, repeat=repeat, role=role, fault=fault)
            rows.append(row)
        self.rows.extend(rows)
        self.save()
        if any(r["http_status"] in (403, 429) or r["cause"] == "blocked" and not self.controlled
               or r["cause"] and r["cause"].endswith(("PermissionDeniedError", "AuthenticationError",
                                                      "RateLimitError", "APIConnectionError"))
               for r in rows):
            raise RuntimeError("Access limited, series stopped")
        return rows

    def save(self):
        atomic_json(self.directory / "batches.json", self.batches)
        atomic_json(self.directory / "summary.json", summarize(self.rows))
        if self.controlled:
            atomic_json(self.directory / "checks.json", self.checks)
        with (self.directory / "observations.csv").open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(self.rows[0]))
            writer.writeheader()
            writer.writerows(self.rows)

    def chain(self, server, db, fault, repeat):
        init_db(db_path=db)
        products = [product(f"http://127.0.0.1:{server.server_port}/{path}", "Desktop lamp")
                    for path in ("target", "neighbor")]
        states, rows = [], []
        for state, phase in [("ok", "initial"), (fault, "failure"), ("recovery", "recovery")]:
            server.state = state
            rows.append(self.batch(products, db, phase, repeat, fault))
            states.append(snapshot(db, products[0]["url"]))
        a, b, c = (pair[0] for pair in rows)
        checks = dict(initial=a["written"] and states[0]["count"] == 1,
                      fault=b["cause"] == fault and b["outcome"] == "error" and b["escalated"],
                      isolated=b["attempts"] == 0 and b["fetches"] == 1 and not b["written"]
                               and b["analyze_ms"] is None and states[0] == states[1],
                      neighbor=all(pair[1]["written"] for pair in rows),
                      recovery=c["prior_hash"] == states[0]["sha256"] and c["written"]
                               and states[2]["count"] == 2 and states[2]["sha256"] != states[0]["sha256"]
                               and c["price_change"] and c["outcome"] == "significant")
        self.checks.append(dict(fault=fault, repeat=repeat, states=states, checks=checks,
                                target_ids=[r["trace_id"] for r in (a,b,c)], passed=all(checks.values())))
        self.save()


def preflight():
    # Windows asyncio.socketpair can otherwise hang before Playwright starts.
    with socket.socket() as listener:
        listener.settimeout(2)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with socket.create_connection(listener.getsockname(), timeout=2):
            listener.accept()[0].close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("fallback", "pilot", "live"))
    parser.add_argument("--chrome", action="store_true", help="Use installed Chrome")
    parser.add_argument("--groq", action="store_true", help="Use Groq also on controlled HTTP stand")
    parser.add_argument("--products", type=Path, help="Approved public HTTPS products JSON")
    args = parser.parse_args()
    controlled = args.mode == "fallback"
    if controlled and args.products:
        parser.error("fallback only runs local pages")
    groq = not controlled or args.groq
    if groq and not os.getenv("GROQ_API_KEY"):
        parser.error("Set GROQ_API_KEY locally")
    repeat_count = (1 if args.groq else 3) if controlled else (1 if args.mode == "pilot" else 4)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + args.mode + "-" + uuid4().hex[:8]
    out = Path("runs/defense") / ("fallback" if controlled else "live") / run_id
    out.mkdir(parents=True)
    print(out, flush=True)
    experiment = Experiment(out, controlled, groq, "chrome" if args.chrome else None)
    config = dict(mode=args.mode, repeats=repeat_count, channel=experiment.channel or "chromium",
                  model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b") if groq else "fixed",
                  workers=2 if controlled else 1, timeout_seconds=60, steps=20,
                  navigation_ms=3000 if controlled else 30000, pacing_seconds=15 if groq else 0,
                  python=platform.python_version(), playwright=version("playwright"), status="started",
                  files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [
                      Path(__file__), Path("src/batch.py"), Path("src/pipeline.py"),
                      Path("src/ingestion/browser_fetcher.py"), Path("src/extraction/prompts.py")]})
    atomic_json(out / "config.json", config)
    stage = "loopback"
    try:
        preflight()
        with tempfile.TemporaryDirectory() as tmp:
            if controlled:
                stage = "stand"
                with stand() as server:
                    for fault in ("http503", "timeout", "blocked"):
                        for r in range(1, repeat_count + 1):
                            experiment.chain(server, Path(tmp) / f"{fault}-{r}.db", fault, r)
                            if not experiment.checks[-1]["passed"]:
                                raise RuntimeError("Controlled chain failed")
            else:
                stage = "products"
                products = public_products(args.products, args.mode == "pilot")
                config.update(product_hash=digest(products), n=len(products),
                              domains=sorted({urlsplit(p["url"]).hostname for p in products}))
                stage = "public"
                rounds = []
                for r in range(1, repeat_count + 1):
                    start = time.perf_counter()
                    for item in products:
                        rows = experiment.batch([item], Path(tmp) / "daily.db", "public", r)
                        if r == 1 and len(experiment.rows) == 2 and not any(x["written"] for x in experiment.rows):
                            raise RuntimeError("Neither initial URL produced a snapshot")
                    rounds.append(dict(repeat=r, n=len(products),
                                       wall_ms=(time.perf_counter() - start) * 1000))
                    atomic_json(out / "rounds.json", rounds)
                if args.mode == "pilot" and not all(row["written"] for row in experiment.rows):
                    raise RuntimeError("Pilot incomplete")
        config["status"] = "complete"
    except Exception as exc:
        config.update(status="stopped", stopped_at=stage, error=type(exc).__name__)
        raise SystemExit(f"{stage}: {type(exc).__name__}. Check environment and partial results in {out}") from None
    finally:
        atomic_json(out / "config.json", config)
    print(f"Done: {len(experiment.rows)} observations, {len(experiment.checks)} chains")


if __name__ == "__main__":
    main()
