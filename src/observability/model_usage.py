"""Admission accounting and list-price estimates for the monitored model."""
import hashlib
import os
import tempfile
from pathlib import Path

MODEL = "openai/gpt-oss-120b"
RATES = {"input": 0.33, "cached_input": 0.17, "output": 0.71,
         "currency": "USD", "per_tokens": 1_000_000, "date": "2026-12-11",
         "source": "https://console.groq.com/docs/model/openai/gpt-oss-120b"}


def context_size(messages, model):
    """Count text using the cached Harmony vocabulary; bound framing separately."""
    texts = [m["content"] for m in messages]
    counter = "utf8_byte_upper_bound"
    tokens = sum(len(s.encode("utf-8")) for s in texts)
    if model == MODEL:
        url = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
        cache = Path(os.environ.get("TIKTOKEN_CACHE_DIR", os.environ.get("DATA_GYM_CACHE_DIR",
                                     str(Path(tempfile.gettempdir()) / "data-gym-cache"))))
        if (cache / hashlib.sha1(url.encode()).hexdigest()).is_file():
            import tiktoken
            encoding = tiktoken.get_encoding("o200k_harmony")
            tokens = sum(len(encoding.encode_ordinary(s)) for s in texts)
            counter = "o200k_harmony"
    framing = 16 * (1 + len(messages))
    return {"content_tokens": tokens, "counter": counter, "framing_allowance": framing,
            "output_reserve": 4096, "total_reserved": tokens + framing + 4096, "context_limit": 131072}


def usage_fields(usage, model):
    def read(obj, name):
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    prompt, completion = read(usage, "prompt_tokens"), read(usage, "completion_tokens")
    cached = read(read(usage, "prompt_tokens_details"), "cached_tokens")
    cost = None
    if model == MODEL and prompt is not None and completion is not None:
        cost = ((prompt-(cached or 0))*RATES["input"] + (cached or 0)*RATES["cached_input"]
                + completion*RATES["output"]) / RATES["per_tokens"]
    return dict(prompt_tokens=prompt, cached_tokens=cached, completion_tokens=completion,
                cost_usd=cost, pricing_basis="uncached_upper_bound" if cached is None else "usage_breakdown")
