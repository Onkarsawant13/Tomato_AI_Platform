import sys
from types import SimpleNamespace

from tomato_shared.embeddings import LocalSentenceTransformer


def test_sentence_transformer_uses_preinstalled_local_model_only(monkeypatch):
    observed = {}

    class FakeSentenceTransformer:
        def __init__(self, model_path, **kwargs):
            observed["model_path"] = model_path
            observed["kwargs"] = kwargs

        def encode(self, texts, **kwargs):
            observed["texts"] = texts
            observed["encode_kwargs"] = kwargs

            class Vectors:
                def tolist(self):
                    return [[0.1, 0.2], [0.3, 0.4]]

            return Vectors()

    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=FakeSentenceTransformer),
    )
    embedder = LocalSentenceTransformer("cached-model-path")
    vectors = embedder.encode(["first", "second"])

    assert observed["model_path"] == "cached-model-path"
    assert observed["kwargs"] == {"device": "cpu", "local_files_only": True}
    assert observed["encode_kwargs"] == {"convert_to_numpy": True, "normalize_embeddings": True}
    assert vectors == [[0.1, 0.2], [0.3, 0.4]]
