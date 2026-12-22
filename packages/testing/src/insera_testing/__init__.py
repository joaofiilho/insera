"""Fixtures compartilhadas pelos testes do Insera (plugin pytest ``insera``)."""

from insera_testing.embeddings import FakeEmbeddings
from insera_testing.llm import FakeLLM
from insera_testing.plugin import DatabaseUnderTest, Seed, owner_connect

__all__ = ["FakeLLM", "FakeEmbeddings", "DatabaseUnderTest", "Seed", "owner_connect"]
