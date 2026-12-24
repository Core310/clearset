#!/usr/bin/env python3
"""Pluggable embedding provider adapters (zero-dep HTTP/Gemini + optional local)."""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Protocol, Tuple

_ORT_SMOKE_RESULT: Optional[Tuple[bool, str]] = None


class Embedder(Protocol):
    provider_name: str
    model_id: str
    dims: int
    default_vec_weight: float

    def embed_documents(self, texts: List[str]) -> List[List[float]]: ...
    def embed_query(self, text: str) -> List[float]: ...


def _post_json(
    url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None, timeout: int = 30
) -> Dict[str, Any]:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Embedding HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Embedding network error: {exc.reason}") from exc


class GeminiEmbedder:
    """Zero-dep Gemini Embedding API client (`gemini-embedding-001` MRL 768d)."""

    provider_name = "gemini"
    default_vec_weight = 1.0

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, dims: int = 768):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY (or GOOGLE_API_KEY) is required for Gemini embeddings.")
        self.model = model or os.getenv("CLEARSET_EMBED_MODEL", "gemini-embedding-001")
        self.dims = int(dims)
        self.model_id = f"{self.model}@{self.dims}"

    def _embed_batch(self, texts: List[str], task_type: str) -> List[List[float]]:
        base = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}"
        headers = {"x-goog-api-key": self.api_key}
        if len(texts) == 1:
            payload = {
                "model": f"models/{self.model}",
                "content": {"parts": [{"text": texts[0]}]},
                "taskType": task_type,
                "outputDimensionality": self.dims,
            }
            data = _post_json(f"{base}:embedContent", payload, headers=headers)
            vals = (data.get("embedding") or {}).get("values")
            if not vals:
                raise RuntimeError("Gemini embedContent returned empty embedding payload")
            return [list(vals)]
        reqs = [
            {
                "model": f"models/{self.model}",
                "content": {"parts": [{"text": t}]},
                "taskType": task_type,
                "outputDimensionality": self.dims,
            }
            for t in texts
        ]
        data = _post_json(f"{base}:batchEmbedContents", {"requests": reqs}, headers=headers)
        vecs = [list(item["values"]) for item in data.get("embeddings", []) if isinstance(item, dict) and item.get("values")]
        if len(vecs) != len(texts):
            raise RuntimeError("Gemini batchEmbedContents returned incomplete embedding payload")
        return vecs

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        out: List[List[float]] = []
        for i in range(0, len(texts), 100):
            out.extend(self._embed_batch(texts[i : i + 100], "RETRIEVAL_DOCUMENT"))
        return out

    def embed_query(self, text: str) -> List[float]:
        return self._embed_batch([text], "RETRIEVAL_QUERY")[0]


class HttpEmbedder:
    """Zero-dep HTTP embedder supporting OpenAI-compatible and Ollama `/api/embed`."""

    default_vec_weight = 1.0

    def __init__(
        self, url: Optional[str] = None, model: Optional[str] = None, api_key: Optional[str] = None, flavor: Optional[str] = None
    ):
        self.api_key = api_key or os.getenv("CLEARSET_EMBED_API_KEY", "")
        oai_url = os.getenv("CLEARSET_EMBED_URL", "").strip()
        ollama_url = os.getenv("CLEARSET_OLLAMA_URL", "").strip() or os.getenv("OLLAMA_HOST", "").strip()
        if url:
            self.url = url.rstrip("/")
            self.flavor = flavor or ("ollama" if "/api/embed" in self.url else "openai")
        elif oai_url:
            self.url = oai_url.rstrip("/")
            self.flavor = flavor or "openai"
        elif ollama_url:
            base = ollama_url if ollama_url.startswith("http") else f"http://{ollama_url}"
            self.url = f"{base.rstrip('/')}/api/embed" if not base.rstrip("/").endswith("/api/embed") else base.rstrip("/")
            self.flavor = "ollama"
        else:
            self.url = "http://127.0.0.1:11434/api/embed"
            self.flavor = flavor or "ollama"

        default_model = "nomic-embed-text" if self.flavor == "ollama" else "text-embedding-3-small"
        self.model = model or os.getenv("CLEARSET_EMBED_MODEL", default_model)
        self.provider_name = self.flavor
        self.model_id = self.model
        self.dims = 0

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        if self.flavor == "ollama":
            data = _post_json(self.url, {"model": self.model, "input": texts}, headers=headers)
            vecs = data.get("embeddings") or ([data["embedding"]] if "embedding" in data else [])
        else:
            if self.url.endswith("/embeddings"):
                ep = self.url
            elif self.url.endswith("/v1"):
                ep = f"{self.url}/embeddings"
            else:
                ep = f"{self.url}/v1/embeddings"
            data = _post_json(ep, {"model": self.model, "input": texts}, headers=headers)
            items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
            vecs = [list(item["embedding"]) for item in items if isinstance(item, dict) and item.get("embedding")]
        if len(vecs) != len(texts):
            raise RuntimeError(f"HTTP embedder ({self.flavor}) returned {len(vecs)} vectors for {len(texts)} inputs")
        if vecs and self.dims == 0:
            self.dims = len(vecs[0])
        return vecs

    def embed_query(self, text: str) -> List[float]:
        return self.embed_documents([text])[0]


class Model2VecEmbedder:
    """Optional offline static embeddings (`pip install clearset[embed-lite]`)."""

    provider_name = "model2vec"
    default_vec_weight = 0.8

    def __init__(self, model: Optional[str] = None):
        try:
            from model2vec import StaticModel  # type: ignore
        except ImportError as exc:
            raise RuntimeError("model2vec is not installed. Run: pip install clearset[embed-lite]") from exc
        self.model = model or os.getenv("CLEARSET_EMBED_MODEL", "minishlab/potion-retrieval-32M")
        self._client = StaticModel.from_pretrained(self.model)
        self.model_id = self.model
        self.dims = int(getattr(self._client, "dim", 512))

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        arr = self._client.encode(texts)
        return [list(map(float, row)) for row in arr]

    def embed_query(self, text: str) -> List[float]:
        return self.embed_documents([text])[0]


def _smoke_test_onnxruntime() -> Tuple[bool, str]:
    """Run an isolated subprocess probe so AVX2 SIGILL cannot crash ClearSet."""
    global _ORT_SMOKE_RESULT
    if _ORT_SMOKE_RESULT is not None:
        return _ORT_SMOKE_RESULT
    try:
        proc = subprocess.run(
            [sys.executable, "-c", "import onnxruntime as ort; print(ort.__version__)"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _ORT_SMOKE_RESULT = (False, f"onnxruntime probe failed: {exc}")
        return _ORT_SMOKE_RESULT
    if proc.returncode < 0:
        _ORT_SMOKE_RESULT = (False, f"onnxruntime crashed with signal {-proc.returncode} (possible AVX2 SIGILL on host CPU)")
    elif proc.returncode != 0:
        _ORT_SMOKE_RESULT = (False, (proc.stderr or proc.stdout or "onnxruntime import failed").strip()[:200])
    else:
        _ORT_SMOKE_RESULT = (True, proc.stdout.strip())
    return _ORT_SMOKE_RESULT


class FastEmbedEmbedder:
    """Optional offline ONNX embeddings (`pip install clearset[embed]`) with SIGILL guard."""

    provider_name = "fastembed"
    default_vec_weight = 1.0

    def __init__(self, model: Optional[str] = None):
        ok, msg = _smoke_test_onnxruntime()
        if not ok:
            raise RuntimeError(f"FastEmbed unavailable: {msg}")
        try:
            from fastembed import TextEmbedding  # type: ignore
        except ImportError as exc:
            raise RuntimeError("fastembed is not installed. Run: pip install clearset[embed]") from exc
        self.model = model or os.getenv("CLEARSET_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
        self._client = TextEmbedding(model_name=self.model)
        self.model_id = self.model
        self.dims = 384

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [list(map(float, vec)) for vec in self._client.embed(texts)]

    def embed_query(self, text: str) -> List[float]:
        return self.embed_documents([text])[0]


def resolve_embedder(provider: Optional[str] = None, model: Optional[str] = None) -> Optional[Any]:
    """Resolve an explicit or env-configured embedder; returns None by default."""
    chosen = (provider if provider is not None else os.getenv("CLEARSET_EMBED_PROVIDER", "")).strip().lower()
    if not chosen or chosen == "none":
        return None
    if chosen == "gemini":
        return GeminiEmbedder(model=model)
    if chosen in ("http", "ollama", "openai"):
        return HttpEmbedder(model=model, flavor=None if chosen == "http" else chosen)
    if chosen == "model2vec":
        return Model2VecEmbedder(model=model)
    if chosen == "fastembed":
        return FastEmbedEmbedder(model=model)
    raise ValueError(f"Unknown embedding provider: {chosen}")
