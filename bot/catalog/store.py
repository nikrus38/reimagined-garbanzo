"""Каталог в рантайме: между /refresh хранится один живой объект."""
from .capabilities import ModelInfo
from .loader import hash_slug


class CatalogStore:
    def __init__(self, models: list[ModelInfo], warnings: list[str]):
        self.replace(models, warnings)

    def replace(self, models: list[ModelInfo], warnings: list[str]) -> None:
        self.models = sorted(models, key=lambda m: m.name.lower())
        self.warnings = warnings
        self._by_slug = {m.slug: m for m in self.models}
        self._by_hash = {hash_slug(m.slug): m for m in self.models}

    def find(self, slug: str | None) -> ModelInfo | None:
        return self._by_slug.get(slug or "")

    def by_hash(self, h: str) -> ModelInfo | None:
        return self._by_hash.get(h)

    def __len__(self) -> int:
        return len(self.models)
