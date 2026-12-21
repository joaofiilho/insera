"""Fixtures compartilhadas pelos testes do Insera (plugin pytest ``insera``)."""

from insera_testing.embeddings import FakeEmbeddings
from insera_testing.plugin import DatabaseUnderTest, Seed, owner_connect

__all__ = ["FakeEmbeddings", "DatabaseUnderTest", "Seed", "owner_connect"]
