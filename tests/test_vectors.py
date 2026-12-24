import io
import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import clearset.embedders as embedders_mod
import clearset.vectors as vectors_mod
from clearset.docs import docs_status, get_docs_db_path, index_documents, init_docs_db, search_documents
from clearset.embedders import FastEmbedEmbedder, GeminiEmbedder, HttpEmbedder
from clearset.vectors import (
    dequantize_int8,
    embed_workspace_chunks,
    quantize_int8,
    reciprocal_rank_fusion,
    vector_search,
)


def _cos(a, b):
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


class _FakeEmbedder:
    provider_name = "fake"
    default_vec_weight = 1.0

    def __init__(self, model_id="fake-v1", dims=4):
        self.model_id = model_id
        self.dims = dims

    def _vec(self, text: str):
        t = text.lower()
        # Map semantic synonyms ("car/automobile", "privacy/confidentiality") to shared axes
        v0 = 1.0 if ("privacy" in t or "confidentiality" in t or "cloaking" in t) else 0.05
        v1 = 1.0 if ("automobile" in t or "vehicle" in t or "car" in t) else 0.05
        v2 = 1.0 if ("wavelet" in t or "haar" in t) else 0.05
        v3 = 0.2
        return [v0, v1, v2, v3]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


class _FakeHttpResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestVectors(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        (self.ws / ".cs").mkdir()
        vectors_mod._MATRIX_CACHE.clear()
        embedders_mod._ORT_SMOKE_RESULT = None

    def tearDown(self):
        vectors_mod._MATRIX_CACHE.clear()
        embedders_mod._ORT_SMOKE_RESULT = None
        self._tmp.cleanup()

    def test_int8_quantization_fidelity_and_zero_vector(self):
        raw = [0.42, -1.15, 0.77, 0.03, -0.51, 0.89, -0.19, 0.64]
        blob, scale, dims = quantize_int8(raw)
        self.assertEqual(dims, len(raw))
        self.assertEqual(len(blob), len(raw))
        recon = dequantize_int8(blob, scale)
        self.assertGreater(_cos(raw, recon), 0.99)

        z_blob, z_scale, z_dims = quantize_int8([0.0, 0.0, 0.0])
        self.assertEqual(z_dims, 3)
        self.assertEqual(z_scale, 1.0)
        self.assertEqual(dequantize_int8(z_blob, z_scale), [0.0, 0.0, 0.0])

    def test_weighted_rrf_ranking(self):
        fused = reciprocal_rank_fusion([10, 20, 30], [30, 40, 10], k=60, fts_weight=1.0, vec_weight=0.5)
        scores = dict(fused)
        # 10 is rank 1 in fts (1/61) + rank 3 in vec (0.5/63) > 30 rank 3 in fts + rank 1 in vec
        self.assertGreater(scores[10], scores[30])
        self.assertIn(40, scores)

    def test_cache_invalidation_and_end_to_end_hybrid_and_mismatch(self):
        (self.ws / "doc_a.md").write_text("# Privacy Note\nConfidentiality safeguards for uploads.\n", encoding="utf-8")
        (self.ws / "doc_b.md").write_text("# Auto Note\nVehicle braking diagnostics.\n", encoding="utf-8")
        idx = index_documents(self.ws)
        self.assertEqual(idx["indexed"], 2)

        emb = _FakeEmbedder(model_id="fake-v1")
        eres = embed_workspace_chunks(self.ws, embedder=emb)
        self.assertEqual(eres["embedded"], 2)
        self.assertEqual(docs_status(self.ws)["embedded_chunks"][0]["model_id"], "fake-v1")

        # Query using synonym "privacy cloaking" (not literally in doc_a's "Confidentiality safeguards"?)
        # Actually doc_a has "Privacy" in heading too; test semantic-only hit with "automobile" -> doc_b ("Vehicle")
        hyb = search_documents(self.ws, "automobile", mode="hybrid", embedder=emb)
        self.assertEqual(hyb["search_mode"], "hybrid")
        self.assertEqual(hyb["results"][0]["rel_path"], "doc_b.md")
        self.assertEqual(hyb["results"][0]["match_source"], "vector")

        # Verify matrix cache hit, then add doc_c and verify automatic cache invalidation
        db_path = get_docs_db_path(self.ws)
        conn = init_docs_db(db_path)
        try:
            hits1 = vector_search(conn, db_path, emb.embed_query("wavelet"), "fake-v1", limit=5)
            self.assertEqual(len(hits1), 2)
        finally:
            conn.close()

        (self.ws / "doc_c.md").write_text("# Signal\nHaar wavelet transform.\n", encoding="utf-8")
        index_documents(self.ws)
        embed_workspace_chunks(self.ws, embedder=emb)

        conn2 = init_docs_db(db_path)
        try:
            hits2 = vector_search(conn2, db_path, emb.embed_query("wavelet"), "fake-v1", limit=5)
            self.assertEqual(len(hits2), 3)
        finally:
            conn2.close()

        # Model mismatch safeguard falls back cleanly to FTS5 with descriptive note
        other_emb = _FakeEmbedder(model_id="other-model-v2")
        mismatch = search_documents(self.ws, "Vehicle", mode="auto", embedder=other_emb)
        self.assertEqual(mismatch["search_mode"], "fts5")
        self.assertIn("model_id mismatch", mismatch["note"])
        self.assertEqual(mismatch["results"][0]["rel_path"], "doc_b.md")

        # Deleting doc_b prunes both doc_chunks and chunk_embeddings cleanly
        (self.ws / "doc_b.md").unlink()
        index_documents(self.ws)
        self.assertEqual(docs_status(self.ws)["embedded_chunks"][0]["chunks"], 2)

    def test_mocked_gemini_and_http_embedders(self):
        def fake_urlopen(req, timeout=30):
            url = req.full_url
            body = json.loads(req.data.decode("utf-8"))
            if "batchEmbedContents" in url:
                return _FakeHttpResp({"embeddings": [{"values": [0.1, 0.2, 0.3]} for _ in body["requests"]]})
            if "embedContent" in url:
                return _FakeHttpResp({"embedding": {"values": [0.1, 0.2, 0.3]}})
            if "/api/embed" in url:
                return _FakeHttpResp({"embeddings": [[0.4, 0.5] for _ in body["input"]]})
            return _FakeHttpResp({"data": [{"index": idx, "embedding": [0.6, 0.7]} for idx, _ in enumerate(body["input"])]})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            gem = GeminiEmbedder(api_key="test-key", dims=3)
            self.assertEqual(len(gem.embed_documents(["a", "b"])), 2)
            self.assertEqual(gem.embed_query("q"), [0.1, 0.2, 0.3])

            oll = HttpEmbedder(url="http://127.0.0.1:11434/api/embed", model="nomic-embed-text")
            self.assertEqual(oll.embed_documents(["x"]), [[0.4, 0.5]])

            oai = HttpEmbedder(url="http://127.0.0.1:8000", model="bge", api_key="k", flavor="openai")
            self.assertEqual(oai.embed_query("x"), [0.6, 0.7])

    def test_fastembed_sigill_subprocess_guard(self):
        sigill = subprocess.CompletedProcess(["python3"], -4, stdout="", stderr="")
        with mock.patch("clearset.embedders.subprocess.run", return_value=sigill):
            with self.assertRaises(RuntimeError) as ctx:
                FastEmbedEmbedder()
        self.assertIn("SIGILL", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
