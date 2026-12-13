import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from uuid import uuid4

from src.pipeline import run_pipeline
from src.product_config import load_products


def _run_product(product, batch_id=None):
    trace_id = uuid4().hex
    common = {"product": product["product_description"], "url": product["url"],
              "observed_at": datetime.now(timezone.utc).isoformat(), "trace_id": trace_id}
    try:
        result = run_pipeline(url=product["url"], product_description=product["product_description"],
                              significance_criteria=product["significance_criteria"],
                              trace_context={"trace_id": trace_id, "batch_id": batch_id,
                                             "run_id": batch_id, "mode": "production"})
        return {**common, "status": result.status.value, "changes": [c.model_dump() for c in result.changes],
                "explanation": result.explanation, "error": None}
    except Exception as error:
        return {**common, "status": "error", "changes": [], "explanation": None,
                "error": type(error).__name__}


def run_batch(max_workers=10):
    if max_workers < 1:
        raise ValueError("max_workers must be at least 1")
    started = time.perf_counter()
    products = load_products()
    batch_id = uuid4().hex
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(partial(_run_product, batch_id=batch_id), products))
    return {"batch_id": batch_id, "duration_ms": (time.perf_counter()-started)*1000,
            "total": len(products), "successful": sum(r["error"] is None for r in results),
            "failed": sum(r["error"] is not None for r in results), "results": results}
