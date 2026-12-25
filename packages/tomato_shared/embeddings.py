from collections.abc import Sequence


class LocalSentenceTransformer:
    def __init__(self, model_path: str, device: str = "cpu"):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "Install the optional embeddings dependencies to use local embeddings"
            ) from exc
        self._model = SentenceTransformer(
            model_path,
            device=device,
            local_files_only=True,
        )

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = self._model.encode(
            list(texts),
            convert_to_numpy=True,
            normalize_embeddings=True,
        )
        return vectors.tolist()
